//! Closed-loop WebSocket load generator.
//!
//!     wsload echo <port> <connections> <seconds> <threads>
//!     wsload room <port> <connections> <seconds> <threads> <room-size>
//!
//! echo: each connection sends a 32-byte text message to /ws/echo, waits for the same bytes to come
//!       back, then sends the next one.
//! room: connections join /ws/room/<n> in groups of <room-size>. A message sent to a room must reach
//!       every member, the sender included. Each connection sends its next message when its own
//!       previous one has come back, and counts everything it receives.
//!
//! One second of warm-up is not counted. Prints one JSON line: messages received per second, messages
//! sent per second, latency from send to the sender's own copy (ms), `errors` (echoes that did not
//! match) and `late` (messages that did not come back within 2 s; those are sent again).
use mio::net::TcpStream;
use mio::{Events, Interest, Poll, Token};
use std::io::{ErrorKind, Read, Write};
use std::sync::{Arc, Barrier};
use std::time::{Duration, Instant};

const KEY: [u8; 4] = [0x37, 0xfa, 0x21, 0x3d];

struct Conn {
    sock: TcpStream,
    buf: Vec<u8>,
    seq: u32,
    sent_at: Instant,
}

fn connect(port: u16, path: &str) -> (TcpStream, Vec<u8>) {
    let mut s = std::net::TcpStream::connect(("127.0.0.1", port)).expect("connect");
    s.set_nodelay(true).unwrap();
    s.set_read_timeout(Some(Duration::from_secs(10))).unwrap();
    // one write: write! on the socket sends each formatted piece as its own segment, and some servers
    // (uWebSockets) answer a request head split that way with 505
    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\
         Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
    );
    s.write_all(req.as_bytes()).unwrap();
    let (mut head, mut chunk) = (Vec::new(), [0u8; 4096]);
    let end = loop {
        let n = s.read(&mut chunk).expect("handshake read");
        assert!(n > 0, "server closed during the handshake");
        head.extend_from_slice(&chunk[..n]);
        if let Some(i) = head.windows(4).position(|w| w == b"\r\n\r\n") {
            break i + 4;
        }
    };
    assert!(head.starts_with(b"HTTP/1.1 101"), "no upgrade: {}", String::from_utf8_lossy(&head[..end.min(80)]));
    s.set_nonblocking(true).unwrap();
    (TcpStream::from_std(s), head[end..].to_vec())
}

/// one masked frame; small payloads only (< 126 bytes)
fn send(sock: &mut TcpStream, opcode: u8, payload: &[u8]) {
    let mut f = Vec::with_capacity(6 + payload.len());
    f.extend_from_slice(&[0x80 | opcode, 0x80 | payload.len() as u8]);
    f.extend_from_slice(&KEY);
    f.extend(payload.iter().enumerate().map(|(i, b)| b ^ KEY[i % 4]));
    let mut done = 0;
    while done < f.len() {
        match sock.write(&f[done..]) {
            Ok(n) => done += n,
            Err(e) if e.kind() == ErrorKind::WouldBlock => std::thread::yield_now(),
            Err(e) => panic!("send failed: {e}"),
        }
    }
}

fn message(c: &mut Conn, id: usize, start: Instant) {
    c.seq = c.seq.wrapping_add(1);
    c.sent_at = Instant::now();
    let text = format!("{:016x}{:08x}{:08x}", c.sent_at.duration_since(start).as_nanos() as u64, id, c.seq);
    send(&mut c.sock, 1, text.as_bytes());
}

struct Totals {
    received: u64,
    sent: u64,
    errors: u64,
    late: u64,
    latencies: Vec<u32>, // microseconds
}

fn run(conns: Vec<(usize, TcpStream, Vec<u8>)>, echo: bool, seconds: u64, go: Arc<Barrier>) -> Totals {
    let mut poll = Poll::new().unwrap();
    let mut events = Events::with_capacity(1024);
    let mut ids = Vec::new();
    let mut cs: Vec<Conn> = Vec::new();
    for (k, (id, mut sock, rest)) in conns.into_iter().enumerate() {
        poll.registry().register(&mut sock, Token(k), Interest::READABLE).unwrap();
        ids.push(id);
        cs.push(Conn { sock, buf: rest, seq: 0, sent_at: Instant::now() });
    }
    go.wait();
    let start = Instant::now();
    let (warm, end) = (start + Duration::from_secs(1), start + Duration::from_secs(1 + seconds));
    let mut t = Totals { received: 0, sent: 0, errors: 0, late: 0, latencies: Vec::new() };
    for (k, c) in cs.iter_mut().enumerate() {
        message(c, ids[k], start);
    }
    let mut chunk = vec![0u8; 1 << 16];
    let mut next_check = start + Duration::from_millis(500);
    loop {
        let now = Instant::now();
        if now >= end {
            return t;
        }
        poll.poll(&mut events, Some(Duration::from_millis(100))).unwrap();
        let now = Instant::now();
        let counting = now >= warm;
        for ev in events.iter() {
            let k = ev.token().0;
            let c = &mut cs[k];
            loop {
                match c.sock.read(&mut chunk) {
                    Ok(0) => panic!("server closed a connection"),
                    Ok(n) => c.buf.extend_from_slice(&chunk[..n]),
                    Err(e) if e.kind() == ErrorKind::WouldBlock => break,
                    Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                    Err(e) => panic!("read failed: {e}"),
                }
            }
            let mut p = 0;
            let mut mine = false;
            while c.buf.len() - p >= 2 {
                let (op, mut len, mut h) = (c.buf[p] & 0x0f, (c.buf[p + 1] & 0x7f) as usize, 2);
                if len == 126 {
                    if c.buf.len() - p < 4 {
                        break;
                    }
                    len = u16::from_be_bytes([c.buf[p + 2], c.buf[p + 3]]) as usize;
                    h = 4;
                } else if len == 127 {
                    panic!("unexpected large frame");
                }
                if c.buf.len() - p < h + len {
                    break;
                }
                let payload = &c.buf[p + h..p + h + len];
                p += h + len;
                match op {
                    1 | 2 => {
                        if counting {
                            t.received += 1;
                        }
                        let own = format!("{:08x}{:08x}", ids[k], c.seq);
                        if len == 32 && payload[16..] == *own.as_bytes() {
                            mine = true;
                            if counting {
                                t.latencies.push(now.duration_since(c.sent_at).as_micros() as u32);
                            }
                        } else if echo && counting {
                            t.errors += 1; // an echo server must return exactly what was sent
                        }
                    }
                    9 => {
                        let pong = payload.to_vec();
                        send(&mut c.sock, 10, &pong);
                    }
                    8 => panic!("server sent a close frame"),
                    _ => {}
                }
            }
            c.buf.drain(..p);
            if mine {
                message(c, ids[k], start);
                if counting {
                    t.sent += 1;
                }
            }
        }
        if now >= next_check {
            next_check = now + Duration::from_millis(500);
            for (k, c) in cs.iter_mut().enumerate() {
                if now.duration_since(c.sent_at) > Duration::from_secs(2) {
                    t.late += 1; // our message has not come back: count it and send another
                    message(c, ids[k], start);
                }
            }
        }
    }
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 6 || (a[1] != "echo" && a[1] != "room") || (a[1] == "room" && a.len() < 7) {
        eprintln!("usage: wsload echo|room <port> <connections> <seconds> <threads> [room-size]");
        std::process::exit(2);
    }
    let echo = a[1] == "echo";
    let (port, n, seconds, threads): (u16, usize, u64, usize) =
        (a[2].parse().unwrap(), a[3].parse().unwrap(), a[4].parse().unwrap(), a[5].parse().unwrap());
    let room: usize = if echo { 1 } else { a[6].parse().unwrap() };
    let mut groups: Vec<Vec<(usize, TcpStream, Vec<u8>)>> = (0..threads).map(|_| Vec::new()).collect();
    for i in 0..n {
        let path = if echo { "/ws/echo".to_string() } else { format!("/ws/room/{}", i / room) };
        let (sock, rest) = connect(port, &path);
        groups[i % threads].push((i, sock, rest));
    }
    std::thread::sleep(Duration::from_millis(300)); // let the servers finish the joins
    let go = Arc::new(Barrier::new(threads));
    let handles: Vec<_> = groups
        .into_iter()
        .map(|g| {
            let go = go.clone();
            std::thread::spawn(move || run(g, echo, seconds, go))
        })
        .collect();
    let mut all = Totals { received: 0, sent: 0, errors: 0, late: 0, latencies: Vec::new() };
    for h in handles {
        let t = h.join().expect("a load thread failed");
        all.received += t.received;
        all.sent += t.sent;
        all.errors += t.errors;
        all.late += t.late;
        all.latencies.extend(t.latencies);
    }
    all.latencies.sort_unstable();
    let pct = |q: f64| match all.latencies.len() {
        0 => 0.0,
        len => all.latencies[((len as f64 * q) as usize).min(len - 1)] as f64 / 1000.0,
    };
    println!(
        "{{\"received_per_s\": {}, \"sent_per_s\": {}, \"p50_ms\": {:.3}, \"p99_ms\": {:.3}, \"errors\": {}, \"late\": {}}}",
        all.received / seconds,
        all.sent / seconds,
        pct(0.50),
        pct(0.99),
        all.errors,
        all.late
    );
}
