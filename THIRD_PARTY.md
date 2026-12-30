# Third-party notices

Caddy and caddy-l4 retain their upstream Apache-2.0 notices. The source tree includes the local changes described in the README.

The native Linux release links AWS-LC v5.15.0, llhttp v9.4.3 and zlib 1.4. The worker's AWS-LC changes are provided as patches. The standard AWS-LC license and notice, llhttp license and zlib notice travel with the source and binary release. See [`licenses`](licenses).

The benchmark obtains nginx from the official Docker image. The separate VPN fixture uses an official stock Xray executable supplied by the operator. nginx and Xray retain their own upstream terms. The published benchmark container derives from the official Python image, which retains base OS packaging notices.

The XHTTP router modifies h2 and Tokio at build time. See [locked versions](experimental/xhttp/Cargo.lock) and [dependency licenses](experimental/xhttp/licenses).

The Siskin engine uses Rustls 0.23.49 with aws-lc-rs 1.20.0 and aws-lc-sys 0.48.0. See the [Siskin Cargo.lock](experimental/siskin/snapshot/rust/Cargo.lock) and [additional notices](experimental/siskin/licenses). The source transformations for Rustls, Tokio and h2 are in the [build kit](experimental/siskin/kit).
