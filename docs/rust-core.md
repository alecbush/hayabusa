# The Rust core

`hayabusa-core` is an optional extension written in Rust. When it is installed, Hayabusa uses it automatically and serves simple requests up to 1.8 times faster: 221,000 requests per second on plain text instead of 120,000 ([Benchmarks](benchmarks.md)). When it is not installed, nothing changes: the framework is pure Python and has no dependencies.

Your code is the same either way. Handlers stay plain synchronous Python functions.

## Install

The core is built from source, so it needs a [Rust toolchain](https://rustup.rs) (1.80 or newer):

```bash
pip install "git+https://github.com/alecbush/fastsync#subdirectory=core"
```

From a checkout: `pip install ./core`.

To check that a server uses it:

```bash
python -c "import hayabusa.server as s; print('Rust core:', s._Fast is not None)"
```

Set `HAYABUSA_CORE=0` to switch it off without uninstalling it.

## What it does

Each worker still runs the same Python event loop. For a connection that is idle between requests, the loop hands the socket to the core, which does four things in one call:

1. reads from the socket,
2. checks whether what arrived is exactly one plain HTTP/1.1 request,
3. calls your handler through the normal Python path (routing, middleware, error handling),
4. writes the response.

"Plain" means all of the following. Anything else goes to the Python parser, byte for byte as it arrived:

- HTTP/1.1, any method except `HEAD`
- the whole request arrived in one read, with nothing after it
- the body, if any, is sized by a single `Content-Length`
- no `Connection`, `Upgrade`, `Expect` or `Transfer-Encoding` header
- exactly one `Host` header, and every header line is well formed

So WebSocket upgrades, chunked uploads, pipelined requests, HTTP/1.0, large uploads and every malformed request take the Python path, and the Python parser remains the only code that decides how to answer unusual input. `@threaded` handlers, streamed responses and responses during shutdown are also finished by the Python loop.

The core also provides `unmask(key, data)`, the XOR that undoes the masking of a WebSocket frame. The Python loop calls it for every frame it reads. It is 7 times faster than the Python version at every size (32 bytes: 0.06 µs against 0.42 µs; 64 KB: 24 µs against 172 µs). Without the core the same function runs in Python.

It also provides `escape(value)`, the HTML escaping that templates apply to every `{{ }}` value. It returns the same text as the Python version, 2 to 4 times faster per value, and takes the 20-row table of the template benchmark from 7.5 to 5.6 µs to render. Without the core the Python version runs.

## How it is checked

- Every test suite runs twice, with the core and with `HAYABUSA_CORE=0`.
- The parser fuzzer (`tests/fuzz_parser.py`) sends each generated input through the core and through the Python parser alone, and fails on any difference in the response, the requests seen by the app, or the decision to close.
- The core's own rule for "plain" and `unmask` have unit tests: `cd core && cargo test`. `tests/test_ws.py` checks that the core's `unmask` and the Python one agree on random inputs, and `tests/test_app.py` does the same for `escape`, including lone surrogates and objects with their own `__str__`.

## Limits

- No prebuilt wheels are published, so installing needs Rust.
- Built and tested on Linux only. The code is written to compile on macOS and Windows, but that has not been tried.
- The core speeds up the server's share of a request. A handler that spends its time in a database gains little: nothing consistent in the PostgreSQL benchmark. WebSocket messages do not pass through the fast path; only their unmasking uses the core.
