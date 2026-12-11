//! Optional fast path for Hayabusa's event loop.
//!
//! `Fast(handler, max_header, max_headers, max_body)(fd)` reads once from a non-blocking socket. If what
//! arrived is exactly one plain HTTP/1.1 request, it calls `handler(method, target, head, body)` and
//! sends the bytes the handler returns. Everything else is handed back to the Python loop untouched,
//! so Python's parser stays the only place that decides how to answer unusual or malformed input.
//!
//! `unmask(key, data)` is the WebSocket masking XOR, for the frames the Python loop reads.
//!
//! Returns:
//!   None    the request was answered in full
//!   bytes   what was read (b"" = the peer closed); the caller continues as if it had called recv()
//!   other   whatever the handler returned that was neither bytes nor None, or
//!           (unsent bytes, None, False, False) when the socket took only part of the response
//! Raises what recv()/send() would: BlockingIOError, InterruptedError, OSError.
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt, PyString};
use std::io::{ErrorKind, Read, Write};
use std::mem::ManuallyDrop;
use std::net::TcpStream;

/// Borrow the socket: the Python socket object keeps owning it, so it must never be closed here.
#[cfg(unix)]
fn borrow(fd: i64) -> ManuallyDrop<TcpStream> {
    use std::os::unix::io::FromRawFd;
    ManuallyDrop::new(unsafe { TcpStream::from_raw_fd(fd as i32) })
}

#[cfg(windows)]
fn borrow(fd: i64) -> ManuallyDrop<TcpStream> {
    use std::os::windows::io::FromRawSocket;
    ManuallyDrop::new(unsafe { TcpStream::from_raw_socket(fd as u64) })
}

fn is_token(c: u8) -> bool {
    c.is_ascii_alphanumeric() || b"!#$%&'*+.^_`|~-".contains(&c)
}

struct Request {
    method_end: usize,
    target: (usize, usize),
    head_end: usize, // index of the "\r\n\r\n" that ends the head
}

/// Some(..) only for a request Python's parser would accept as-is with nothing left over: one complete
/// HTTP/1.1 request, body (if any) sized by a single Content-Length, no Connection, Upgrade, Expect or
/// Transfer-Encoding header, not HEAD. Stricter than Python on purpose: when in doubt, None.
fn parse(b: &[u8], max_header: usize, max_headers: usize, max_body: usize) -> Option<Request> {
    let mut p = 0;
    while p < b.len() && b[p].is_ascii_uppercase() {
        p += 1;
    }
    if p == 0 || b.get(p) != Some(&b' ') || &b[..p] == b"HEAD" {
        return None;
    }
    let method_end = p;
    p += 1;
    let target_start = p;
    if b.get(p) != Some(&b'/') {
        return None;
    }
    while p < b.len() && (0x21..=0x7e).contains(&b[p]) {
        p += 1;
    }
    let target = (target_start, p);
    if !b[p..].starts_with(b" HTTP/1.1\r\n") {
        return None;
    }
    p += 11;
    let (mut hosts, mut lines, mut body_len) = (0, 0, None);
    while !b[p..].starts_with(b"\r\n") {
        lines += 1;
        if lines > max_headers {
            return None;
        }
        let name_start = p;
        while p < b.len() && is_token(b[p]) {
            p += 1;
        }
        if p == name_start || b.get(p) != Some(&b':') {
            return None;
        }
        let name = &b[name_start..p];
        p += 1;
        let value_start = p;
        while p < b.len() && (b[p] == b'\t' || (b[p] >= 0x20 && b[p] != 0x7f)) {
            p += 1;
        }
        if !b[p..].starts_with(b"\r\n") {
            return None; // a control character, a bare CR or LF, or the head is not complete yet
        }
        let value = &b[value_start..p];
        p += 2;
        let is = |s: &[u8]| name.eq_ignore_ascii_case(s);
        if is(b"host") {
            hosts += 1;
        } else if is(b"connection") || is(b"upgrade") || is(b"expect") || is(b"transfer-encoding") {
            return None;
        } else if is(b"content-length") {
            let v = value.trim_ascii();
            if body_len.is_some() || v.is_empty() || v.len() > 12 || !v.iter().all(u8::is_ascii_digit) {
                return None;
            }
            body_len = Some(v.iter().fold(0u64, |n, c| n * 10 + (c - b'0') as u64)); // 12 digits fit; usize may be 32-bit
        }
    }
    let head_end = p - 2;
    let n = body_len.unwrap_or(0);
    if hosts != 1 || head_end > max_header || n > max_body as u64 || b.len() as u64 != p as u64 + 2 + n {
        return None;
    }
    Some(Request { method_end, target, head_end })
}

#[pyclass]
struct Fast {
    handler: Py<PyAny>,
    max_header: usize,
    max_headers: usize,
    max_body: usize,
    buf: Vec<u8>,
}

#[pymethods]
impl Fast {
    #[new]
    fn new(handler: Py<PyAny>, max_header: usize, max_headers: usize, max_body: usize) -> Self {
        Fast { handler, max_header, max_headers, max_body, buf: vec![0; 65536] }
    }

    fn __call__(&mut self, py: Python<'_>, fd: i64) -> PyResult<Py<PyAny>> {
        if fd < 0 {
            return Err(PyOSError::new_err("bad file descriptor"));
        }
        let sock = borrow(fd);
        let n = (&*sock).read(&mut self.buf)?;
        let data = &self.buf[..n];
        let Some(r) = parse(data, self.max_header, self.max_headers, self.max_body) else {
            return Ok(PyBytes::new(py, data).into_any().unbind());
        };
        let args = (
            PyBytes::new(py, &data[..r.method_end]),
            PyBytes::new(py, &data[r.target.0..r.target.1]),
            PyBytes::new(py, &data[..r.head_end]),
            PyBytes::new(py, &data[r.head_end + 4..]),
        );
        let res = self.handler.bind(py).call1(args)?;
        if res.is_none() {
            // the handler ran nothing and wants the Python loop to take this request
            return Ok(PyBytes::new(py, &self.buf[..n]).into_any().unbind());
        }
        let Ok(out) = res.cast::<PyBytes>() else {
            return Ok(res.unbind());
        };
        let out = out.as_bytes();
        let sent = match (&*sock).write(out) {
            Ok(sent) => sent,
            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::Interrupted) => 0,
            Err(e) => return Err(e.into()),
        };
        if sent == out.len() {
            return Ok(py.None());
        }
        Ok((PyBytes::new(py, &out[sent..]), py.None(), false, false).into_pyobject(py)?.into_any().unbind())
    }
}

/// out = data XOR key, the key repeated (RFC 6455 5.3).
fn xor_key(key: [u8; 4], data: &[u8], out: &mut [u8]) {
    for (i, (o, b)) in out.iter_mut().zip(data).enumerate() {
        *o = b ^ key[i & 3];
    }
}

/// XOR `data` with the 4-byte WebSocket masking key, repeated.
#[pyfunction]
fn unmask<'py>(py: Python<'py>, mask: &[u8], data: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    let key: [u8; 4] = mask.try_into().map_err(|_| PyValueError::new_err("the masking key is 4 bytes"))?;
    PyBytes::new_with(py, data.len(), |out| {
        xor_key(key, data, out);
        Ok(())
    })
}

/// Escape `v` for HTML text and quoted attributes: `str(v)` with & < > " ' replaced. An int skips the scan.
/// The same text as hayabusa.templates._e, which stays the fallback.
#[pyfunction]
fn escape<'py>(v: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = v.py();
    let text = if v.is_exact_instance_of::<PyString>() { v.clone() } else { v.str()?.into_any() };
    if v.is_exact_instance_of::<PyInt>() {
        return Ok(text);
    }
    let s = text.cast::<PyString>()?;
    let Ok(rs) = s.to_str() else {
        // a lone surrogate: Python can hold it, Rust's str cannot, so do what the Python version does
        let mut t = text.clone();
        for (from, to) in [("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("\"", "&quot;"), ("'", "&#x27;")] {
            t = t.call_method1("replace", (from, to))?;
        }
        return Ok(t);
    };
    let Some(first) = rs.bytes().position(|b| matches!(b, b'&' | b'<' | b'>' | b'"' | b'\'')) else {
        return Ok(text);
    };
    let mut out = String::with_capacity(rs.len() + 16);
    out.push_str(&rs[..first]);
    for c in rs[first..].chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            c => out.push(c),
        }
    }
    Ok(PyString::new(py, &out).into_any())
}

#[pymodule]
fn hayabusa_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Fast>()?;
    m.add_function(wrap_pyfunction!(unmask, m)?)?;
    m.add_function(wrap_pyfunction!(escape, m)?)
}

#[cfg(test)]
mod tests {
    use super::parse;

    #[test]
    fn xor_key_repeats_the_key() {
        let mut out = [0u8; 6];
        super::xor_key([1, 2, 3, 4], b"abcdef", &mut out);
        assert_eq!(out, [b'a' ^ 1, b'b' ^ 2, b'c' ^ 3, b'd' ^ 4, b'e' ^ 1, b'f' ^ 2]);
    }

    fn ok(b: &[u8]) -> bool {
        parse(b, 16384, 100, 1 << 20).is_some()
    }

    #[test]
    fn accepts_only_plain_complete_requests() {
        assert!(ok(b"GET /a?b=1 HTTP/1.1\r\nHost: x\r\nAccept: */*\r\n\r\n"));
        assert!(ok(b"POST /a HTTP/1.1\r\nhOsT: x\r\nContent-Length: 3\r\n\r\nabc"));
        for bad in [
            &b"GET / HTTP/1.1\r\n\r\n"[..],                                  // no Host
            b"GET / HTTP/1.1\r\nHost: x\r\nHost: y\r\n\r\n",                 // two Hosts
            b"GET / HTTP/1.0\r\nHost: x\r\n\r\n",
            b"HEAD / HTTP/1.1\r\nHost: x\r\n\r\n",
            b"get / HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET /a b HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: x\r\nExpect: 100-continue\r\nContent-Length: 1\r\n\r\na",
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nab",    // body incomplete
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nabcd",  // bytes left over
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 1\r\nContent-Length: 1\r\n\r\na",
            b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: +1\r\n\r\na",
            b"GET / HTTP/1.1\r\nHost: x\r\n\r\nGET / HTTP/1.1\r\nHost: x\r\n\r\n", // pipelined
            b"GET / HTTP/1.1\r\nHost: x\r\nA : b\r\n\r\n",                   // space before the colon
            b"GET / HTTP/1.1\r\nHost: x\r\n folded\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: x\r\nA: b\nB: c\r\n\r\n",              // bare LF
            b"GET / HTTP/1.1\r\nHost: x\r\nA: \x00\r\n\r\n",
            b"\r\nGET / HTTP/1.1\r\nHost: x\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: x\r\n",                                // head incomplete
            b"GET / HTTP/1.1\r\nHost: x",
            b"",
        ] {
            assert!(!ok(bad), "{:?}", String::from_utf8_lossy(bad));
        }
        assert!(parse(b"GET / HTTP/1.1\r\nHost: x\r\nA: b\r\n\r\n", 16384, 1, 0).is_none()); // too many headers
    }
}
