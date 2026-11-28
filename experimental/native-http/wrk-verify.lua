-- Research load verification; no pipelining, one request per connection cycle.
local threads = {}
function setup(thread)
  table.insert(threads, thread)
end
function init(args)
  checked, bad_status, bad_payload = 0, 0, 0
  expected = string.rep("b", 1024)
end
function response(status, headers, body)
  checked = checked + 1
  if status ~= 200 then bad_status = bad_status + 1 end
  if body ~= expected then bad_payload = bad_payload + 1 end
end
function done(summary, latency, requests)
  local n, s, p = 0, 0, 0
  for _, thread in ipairs(threads) do
    n = n + thread:get("checked")
    s = s + thread:get("bad_status")
    p = p + thread:get("bad_payload")
  end
  local e = summary.errors
  io.write(string.format('BEDOLAGA_JSON {"requests":%.0f,"verified_responses":%.0f,"bad_status":%.0f,"bad_payload":%.0f,"seconds":%.6f,"requests_per_second":%.6f,"p50_ms":%.6f,"p95_ms":%.6f,"p99_ms":%.6f,"connect_errors":%.0f,"read_errors":%.0f,"write_errors":%.0f,"status_errors":%.0f,"timeout_errors":%.0f}\n',
    summary.requests, n, s, p, summary.duration / 1e6,
    summary.requests * 1e6 / summary.duration, latency:percentile(50) / 1000,
    latency:percentile(95) / 1000, latency:percentile(99) / 1000,
    e.connect, e.read, e.write, e.status, e.timeout))
end
