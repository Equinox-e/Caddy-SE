#[cfg(target_os = "linux")]
mod linux {
    use std::collections::VecDeque;
    use std::num::NonZeroU64;
    use std::io;
    use std::mem::size_of;
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
    use std::sync::{Arc, Mutex};
    use std::time::{Duration, Instant};
    use tokio::io::unix::AsyncFd;
    use tokio::sync::oneshot;
    use tokio::task::JoinHandle;

    const MAX_WAITERS: usize = 64;

    struct Waiter {
        id: Option<NonZeroU64>,
        deadline: Instant,
        sender: oneshot::Sender<()>,
    }

    #[derive(Default)]
    struct Schedule {
        closed: bool,
        next_id: u64,
        pending: VecDeque<Waiter>,
    }

    struct Clock {
        fd: AsyncFd<OwnedFd>,
        schedule: Mutex<Schedule>,
    }

    pub struct TailClock {
        clock: Arc<Clock>,
        task: JoinHandle<()>,
        hold: Duration,
        cancel_wait: bool,
    }

    struct PendingWait<'a> {
        clock: &'a Clock,
        id: Option<NonZeroU64>,
    }

    impl Drop for PendingWait<'_> {
        fn drop(&mut self) {
            if let Some(id) = self.id {
                self.clock.cancel(id);
            }
        }
    }

    impl TailClock {
        pub fn from_environment() -> Option<Self> {
            let micros = std::env::var("CADDY_SE_EXPERIMENT_XHTTP_BATCH_END").ok()?.parse().ok()?;
            if !(1..=256).contains(&micros) {
                return None;
            }
            let cancel_wait = std::env::var_os("CADDY_SE_EXPERIMENT_H2_CANCEL_TAIL_TIMER").is_some_and(|mode| mode == "1");
            Self::new(Duration::from_micros(micros), cancel_wait).ok()
        }

        fn new(hold: Duration, cancel_wait: bool) -> io::Result<Self> {
            // SAFETY: timerfd_create has no pointer arguments. Own the returned
            // descriptor exactly once before registering it with the reactor.
            let fd = unsafe { libc::timerfd_create(libc::CLOCK_MONOTONIC, libc::TFD_CLOEXEC | libc::TFD_NONBLOCK) };
            if fd < 0 {
                return Err(io::Error::last_os_error());
            }
            let fd = unsafe { OwnedFd::from_raw_fd(fd) };
            // SAFETY: AsyncFd owns this descriptor until deregistration. No
            // code changes or closes the inner OwnedFd while it is registered.
            let fd = unsafe { AsyncFd::register_with_interest(fd, tokio::io::Interest::READABLE) }?;
            let clock = Arc::new(Clock { fd, schedule: Mutex::new(Schedule::default()) });
            let task = tokio::spawn(Arc::clone(&clock).run());
            Ok(Self { clock, task, hold, cancel_wait })
        }

        pub async fn wait(&self) {
            let (receiver, id) = {
                let mut schedule = self.clock.schedule.lock().unwrap();
                if schedule.closed || schedule.pending.len() >= MAX_WAITERS {
                    return;
                }
                let deadline = Instant::now() + self.hold;
                if schedule.pending.is_empty() && self.clock.arm(Some(deadline)).is_err() {
                    schedule.closed = true;
                    return;
                }
                let id = if self.cancel_wait {
                    schedule.next_id = schedule.next_id.wrapping_add(1).max(1);
                    NonZeroU64::new(schedule.next_id)
                } else {
                    None
                };
                let (sender, receiver) = oneshot::channel();
                schedule.pending.push_back(Waiter { id, deadline, sender });
                (receiver, id)
            };
            let mut pending = PendingWait { clock: &self.clock, id };
            let _ = receiver.await;
            pending.id = None;
        }
    }

    impl Drop for TailClock {
        fn drop(&mut self) {
            self.task.abort();
        }
    }

    impl Clock {
        fn arm(&self, deadline: Option<Instant>) -> io::Result<()> {
            let wait = deadline.map_or(Duration::ZERO, |deadline| {
                deadline.saturating_duration_since(Instant::now()).max(Duration::from_nanos(1))
            });
            let time = libc::itimerspec {
                it_interval: libc::timespec { tv_sec: 0, tv_nsec: 0 },
                it_value: libc::timespec {
                    tv_sec: wait.as_secs() as libc::time_t,
                    tv_nsec: wait.subsec_nanos() as libc::c_long,
                },
            };
            // SAFETY: `time` remains initialized for this call and no old value is requested.
            let result = unsafe { libc::timerfd_settime(self.fd.get_ref().as_raw_fd(), 0, &time, std::ptr::null_mut()) };
            if result == 0 { Ok(()) } else { Err(io::Error::last_os_error()) }
        }

        fn cancel(&self, id: NonZeroU64) {
            let mut schedule = self.schedule.lock().unwrap();
            let Some(index) = schedule.pending.iter().position(|waiter| waiter.id == Some(id)) else {
                return;
            };
            schedule.pending.remove(index);
            if index == 0 && self.arm(schedule.pending.front().map(|waiter| waiter.deadline)).is_err() {
                schedule.closed = true;
                schedule.pending.clear();
            }
        }

        async fn run(self: Arc<Self>) {
            let mut ready = Vec::new();
            while let Ok(mut event) = self.fd.readable().await {
                match event.try_io(|fd| consume(fd.get_ref())) {
                    Err(_) => continue,
                    Ok(Err(_)) => break,
                    Ok(Ok(())) => {}
                }
                let run = {
                    let now = Instant::now();
                    let mut schedule = self.schedule.lock().unwrap();
                    while schedule.pending.front().is_some_and(|waiter| waiter.deadline <= now) {
                        ready.push(schedule.pending.pop_front().unwrap().sender);
                    }
                    schedule.pending.front().is_none_or(|waiter| self.arm(Some(waiter.deadline)).is_ok())
                };
                for sender in ready.drain(..) {
                    let _ = sender.send(());
                }
                if !run {
                    break;
                }
            }
            let pending = {
                let mut schedule = self.schedule.lock().unwrap();
                schedule.closed = true;
                std::mem::take(&mut schedule.pending)
            };
            drop(pending);
        }
    }

    fn consume(fd: &OwnedFd) -> io::Result<()> {
        let mut expirations = 0u64;
        // SAFETY: the timer descriptor reads one initialized eight-byte word into our buffer.
        let result = unsafe {
            libc::read(fd.as_raw_fd(), (&raw mut expirations).cast(), size_of::<u64>())
        };
        if result == size_of::<u64>() as isize {
            Ok(())
        } else if result < 0 {
            Err(io::Error::last_os_error())
        } else {
            Err(io::ErrorKind::UnexpectedEof.into())
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[tokio::test]
        async fn cancelled_wait_releases_its_queue_slot() {
            use std::{future::{Future, poll_fn}, task::Poll};
            let clock = TailClock::new(Duration::from_secs(5), true).unwrap();
            let mut first = Box::pin(clock.wait());
            let mut second = Box::pin(clock.wait());
            let mut third = Box::pin(clock.wait());
            poll_fn(|cx| {
                assert!(first.as_mut().poll(cx).is_pending());
                assert!(second.as_mut().poll(cx).is_pending());
                assert!(third.as_mut().poll(cx).is_pending());
                Poll::Ready(())
            }).await;
            assert_eq!(clock.clock.schedule.lock().unwrap().pending.len(), 3);
            drop(second);
            assert_eq!(clock.clock.schedule.lock().unwrap().pending.len(), 2);
            drop(first);
            assert_eq!(clock.clock.schedule.lock().unwrap().pending.len(), 1);
            drop(third);
            let schedule = clock.clock.schedule.lock().unwrap();
            assert!(schedule.pending.is_empty());
            assert!(!schedule.closed);
        }

        #[tokio::test]
        async fn one_descriptor_releases_both_waiters() {
            let hold = Duration::from_micros(144);
            let clock = TailClock::new(hold, true).unwrap();
            let started = Instant::now();
            tokio::time::timeout(Duration::from_secs(2), async {
                tokio::join!(clock.wait(), clock.wait());
            }).await.unwrap();
            assert!(started.elapsed() >= hold);
        }
    }
}

#[cfg(target_os = "linux")]
pub use linux::TailClock;

#[cfg(not(target_os = "linux"))]
pub struct TailClock;

#[cfg(not(target_os = "linux"))]
impl TailClock {
    pub fn from_environment() -> Option<Self> {
        None
    }

    pub async fn wait(&self) {}
}



use tokio::sync::watch;

#[derive(Clone, Copy, Default)]
struct PacketState {
    active: usize,
    generation: u64,
}

pub(crate) struct PacketActivity(watch::Sender<PacketState>);

impl PacketActivity {
    pub(crate) fn new() -> Self {
        Self(watch::channel(PacketState::default()).0)
    }

    pub(crate) fn start(&self) -> ActivePacket {
        self.0.send_modify(|state| {
            state.active += 1;
            state.generation = state.generation.wrapping_add(1);
        });
        ActivePacket(self.0.clone())
    }

    pub(crate) fn observe(&self) -> Option<SequentialGet> {
        let state = self.0.subscribe();
        let snapshot = *state.borrow();
        (snapshot.active == 0).then_some(SequentialGet {
            state,
            generation: snapshot.generation,
        })
    }
}

pub(crate) struct ActivePacket(watch::Sender<PacketState>);

impl Drop for ActivePacket {
    fn drop(&mut self) {
        self.0.send_modify(|state| state.active -= 1);
    }
}

pub(crate) struct SequentialGet {
    state: watch::Receiver<PacketState>,
    generation: u64,
}

impl SequentialGet {
    async fn wait_for_packet(&mut self) {
        let generation = self.generation;
        let _ = self.state.wait_for(|state| state.generation != generation).await;
    }
}

pub(crate) struct TerminalWait<'a> {
    clock: &'a TailClock,
    observation: SequentialGet,
}

impl<'a> TerminalWait<'a> {
    pub(crate) fn new(clock: &'a TailClock, observation: SequentialGet) -> Self {
        Self { clock, observation }
    }

    pub(crate) async fn wait(mut self) {
        tokio::select! {
            biased;
            _ = self.observation.wait_for_packet() => {}
            _ = self.clock.wait() => {}
        }
    }
}

#[cfg(test)]
mod packet_tests {
    use super::*;
    use std::{future::poll_fn, task::Poll, time::Duration};

    #[tokio::test]
    async fn sequential_get_observes_overlapping_and_completed_packets() {
        let activity = PacketActivity::new();
        let mut before = activity.observe().unwrap();

        let first = activity.start();
        let second = activity.start();
        assert!(activity.observe().is_none());
        drop(first);
        assert!(activity.observe().is_none());
        drop(second);

        tokio::time::timeout(Duration::from_secs(1), before.wait_for_packet())
            .await.unwrap();

        let mut after = activity.observe().unwrap();
        let mut wait = std::pin::pin!(after.wait_for_packet());
        poll_fn(|cx| {
            assert!(wait.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        }).await;
        let _packet = activity.start();
        tokio::time::timeout(Duration::from_secs(1), wait).await.unwrap();
    }
}
