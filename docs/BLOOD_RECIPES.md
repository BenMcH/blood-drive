# Blood 0.0.19 recipes for blood-drive

Verified with `BLOOD_CPU=generic` in scratch package `/tmp/bd-probe` (no source changes here).
Discover APIs with `blood map --sig 'http.*'` / `blood guide packages|std|ffi|language`; sigs in
`~/.blood/toolchains/v0.0.19/share/skill/{std.sig,pkg.sig,references/}`.

## 0. Manifest wiring

```blood
Package {
    name: "blood_drive"
    version: "0.1.0"
    entry: "blood_drive.main"
    ffi: Ffi { symbols: ["getpid", "gettimeofday", "usleep", "ioctl", "write"] }
    deps: [
        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
    ]
    grants: [
        Grant { via: ["http", "schedule"], caps: [.Clock] }
        Grant { via: ["http", "tls"], caps: [.Fs] }
        Grant { via: ["http", "tls.io"], caps: [.Fs, .Net] }
    ]
}
```
`blood pkg add http` prints these cap/grant lines (non-interactively it may only say "authority
approval required"; edit `package.blood`, then `blood pkg lock`). `blood check` before lock fails
`package.lock: external dependency needs blood pkg lock`.

## 1. HTTPS client

Verified live: POST with dummy bearer to `https://api.openai.com/v1/chat/completions` -> `401`
JSON; local listener with `allow_http/allow_private_ips` -> `201` echoing auth/content-type/body.

```blood
namespace blood_drive

priv fn post_json(url: str) needs { std.sys.Stdio, http.Client } {
    let body: str = "{\"model\":\"gpt-4o-mini\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}"
    let req: http.ClientRequest = try {
        http.ClientRequest.post(url)
            .with_bearer("sk-dummy-key")?                 // fails http.InvalidHeader
            .with_header("Content-Type", "application/json")?
            .with_text_body(body)                         // or .with_json_body(body)
            .with_timeout(http.ClientTimeout {
                connect_ms: 5_000, headers_ms: 10_000, total_ms: 20_000, idle_ms: 10_000 })
    } catch { http.InvalidHeader => { std.sys.Stdio.eprintln("bad header"); return } }
    let res: http.ClientResponse = try {
        http.Client.execute(req)?                      // needs http.Client, fails ClientError
    } catch { err => { std.sys.Stdio.eprintln(http.ClientError.describe(err)); return } }
    // res.status: u16, res.body: Vec<u8>, res.headers: ClientHeaders
    let text: str = try { res.text()? } catch { err => { let _ = err; "<non-utf8>" } }
    let ok: bool = try {
        std.sys.Stdio.write_out("status=${res.status} len=${res.body.len()} $text\n")?
        true
    } catch { std.sys.IoError { .. } => false }
    let _ = ok
}

pub fn main() -> u8 needs {
    std.sys.Stdio, std.sys.Env, std.sys.Host, std.sys.Net, std.sys.Clock,
    std.sys.Poll, std.sys.Random, std.sys.TlsRoots, std.sys.Dns
} {
    provide { std.tasks.PoolTasks } {
        provide { http.DnsLookup } {
            provide { http.ClientFetch(http.ClientFetchConfig.default()) } {
                post_json("https://api.openai.com/v1/chat/completions")
            }
        }
    }
    0
}
```
- Don't put provided services (`http.Client`, `http.HostLookup`, `std.tasks.Tasks`) in `main`'s
  `needs`; missing layer -> `service_wiring`. `ClientTimeout` defaults 10s connect/30s
  headers/60s total/30s idle (0 disables a phase); `ClientFetch` is single-hop, buffers up to
  `max_response_bytes` (8 MiB default). Errors: `ClientError.Request/.Response`; use
  `.describe`, `.status`, `.is_retryable`. Redirects/retries: `execute_with_redirects` /
  `execute_with_retry`. TLS/crypto is pre-alpha/unaudited. Local HTTP:
  `ClientFetchConfig { allow_http: true, allow_private_ips: true }`; default refuses `http://`
  (`RequestError.Insecure`, "http is not allowed") and private IPs.
- **WebSocket client exists** (`client/ws_client.blood`, compile-verified only):
  `http.WsConn.connect(url, [("Authorization","Bearer tok")], .Some("realtime"),
  http.WsDialConfig {})?` needs `Net, Poll, Clock, Random, TlsRoots, HostLookup`; consume via
  `close(move conn, http.WsClose.normal(), 2000u64)` or `abort`. `next_event(deadline_ns)? ->
  Option<WsEvent>`; `send_text(text, deadline_ns)?`; `WsEvent = Opened{protocol} |
  Message(Text/Binary) | Ping | Pong | Closed`; `WsDialConfig { allow_insecure,
  allow_private_ips, connect_timeout_ms, client }` settable. Sans-I/O `http.WsClient` too;
  handshake uses `std.crypto` even without TLS.

## 2. JSON
### (a) `@derive(std.Json)`

```blood
@derive(std.Json, std.Eq) struct Msg { role: str, content: str }
@derive(std.Json, std.Eq) struct ChatReq {
    model: str, messages: Vec<Msg>,
    temperature: Option<f64> = .None, max_tokens: u64 = 64,
}
@derive(std.Json, std.Eq) struct Choice { index: u64, text: str }
@derive(std.Json, std.Eq) struct Usage { prompt_tokens: u64, completion_tokens: u64 }
@derive(std.Json, std.Eq) struct ChatResp { id: str, choices: Vec<Choice>, usage: Option<Usage> = .None }

let req = ChatReq { model: "x", messages: [Msg { role: "user", content: "hi \"there\"\n" }], temperature: .Some(0.2) }
let json: str = std.json.encode(req)
let back: ChatReq = std.json.decode<ChatReq>(json)?      // fails std.json.Bad
let back2: ChatReq = std.json.decode_bytes<ChatReq>(bytes)?
```
Option fields default `.None`; `Some`/`None` round-trip. `Bad` has `.offset/.path/.format`.
### (b) Arbitrary JSON: `std.json.Cursor`

```blood
let c = std.json.Cursor.new(src)                          // src: [u8], borrows input
assert c.kind()? == std.json.Kind.Object                  // Null|Bool|Number|Str|Array|Object
let method: str = c.field("method")?.as_str()?
let id: i64 = c.field("id")?.as_i64()?
let or0: u64 = c.u64_or("id", 0u64)?
let maybe: Option<str> = c.opt_str("method")?             // opt_field/str/u64/i64/f64/bool
let args = c.field("params")?.field("arguments")?         // arbitrary nested object
let x: u64 = args.field("x")?.as_u64()?
let mods = args.field("mods")?
let first: str = mods.index(0)?.as_str()?
let raw: [u8] = args.field("extra")?.raw()?               // raw JSON bytes of sub-value
let back: ChatResp = c.decode<ChatResp>()?                // decode subtree
let it = args
loop { match it.next_field()? {                           // Option<std.json.Field>
    .Some(f) => { let k: str = f.key_str()?; let v = f.value; let _ = (k, v) },
    .None => break,
} }
let mi = mods
loop { match mi.next_elem()? { .Some(e) => { let _ = e.as_str()? }, .None => break } }
// also: skip_value(), next_doc(), as_u64/as_i64/as_f64/as_bool/as_str_raw
```
Gotcha: `?` on `Option` needs an Option/Result-returning enclosing fn; in `test`/`main` use
`??` or match (`let .Some(x) = ... else { ... }`).
### (c) Dynamic JSON / escaping

`std.json.Writer` (verified exact output) handles escaping automatically:

```blood
let w = std.json.Writer.new()                 // .with_capacity(n), .from_bytes(move Bytes)
w.begin_object()
w.field_str("jsonrpc", "2.0"); w.field_u64("id", 1u64); w.field_str("method", "tools/list")
w.field_object("params", |mut ww: std.json.Writer| {
    ww.field_array("tools", |mut wa: std.json.Writer| {
        wa.begin_object(); wa.field_str("name", "x\"y"); wa.field_bool("ok", true); wa.end_object() }) })
w.end_object()
let out: str = w.finish()                     // finish_bytes() -> std.bytes.Bytes
// also: key, str, u64, i64, f64, bool, null, value<T: std.Json>, raw(json)?, field_opt<T>,
//       field<T>, field_null, field_i64/f64/bool/str, begin/end_array
```
- `std.json.encode(s)` for `str` returns a **complete quoted JSON string** with escapes.
- `std.json.push_str(mut bytes, s)` / `push_str_bytes` also append a **complete quoted string
  including `"`** — not interior text. For a pre-quoted field (`{"data":` ... `}`) use
  `Writer`, or push the whole quoted value. `str_encoded_len`, `push_escape_byte`,
  `push_str_bytes_with(..., PutStrOptions{escape_del,escape_non_ascii})` also exist.
- Large base64 PNG: `base64_str` allocates encoded text; `Writer.field_str` copies it into its
  `Bytes` (~2× encoded size live). For known-safe base64 allocate `Bytes.with_capacity(exact)`
  and push `"{\"data\":\"" + b64 + "\"}"` to skip escaping copy. `std.perf.heap_allocs()/
  heap_bytes()/buffer_copies()` are monotonic per-thread counters if you measure.

## 3. Base64 + binary files

```blood
// std.enc.Base64: Standard, StandardNoPad, Url, UrlNoPad; Base64Mode: Strict, Lenient
let bytes: Vec<u8> = std.sys.Fs.read("/tmp/x.png")?           // needs std.sys.Fs, fails IoError
let b64: str = std.enc.base64_str(bytes.view_of(), std.enc.Base64.Standard)
let need: u64 = std.enc.base64_encoded_len(bytes.len(), std.enc.Base64.Standard)
let out: str = std.text.with_capacity(need)
std.enc.push_base64(mut out, bytes.view_of(), bytes.len(), std.enc.Base64.Standard) // same as b64
let small: [u8; 4] = [0u8; 4]
let n: u64 = std.enc.base64_encode_into([1u8,2u8,3u8], std.enc.Base64.Standard, mut small) // n=4, "AQID"
let raw: Vec<u8> = std.enc.base64_decode_vec(b64, std.enc.Base64.Standard)? // Malformed on bad input
// also decode_into(s, alphabet, mut out) -> u64; decode_with(s, alphabet, mode, mut buf)
```
Verified: `[0xff,0xfe,0xfd]` -> `//79`; `[1,2,3]` -> `AQID`; `[1]` -> `AQ==`; `StandardNoPad`
-> `AQID`. Reading a file of bytes and base64-encoding works.

```blood
std.sys.Fs.write(path, png_vec)?            // takes Vec<u8> by value (moves it)
let back: Vec<u8> = std.sys.Fs.read(path)?
let text: str = std.sys.Fs.read_text(path)? // fails { IoError, Malformed } (binary -> Malformed)
std.sys.write_text(path, "hi\n")?           // or std.sys.Fs.write_text
let ok: bool = std.sys.Fs.exists(path)?
std.sys.Fs.make_dir_all(dir)?; std.sys.Fs.list(dir)?
std.sys.Fs.write_atomic(path, bytes)?; std.sys.Fs.read_into(path, mut bytes_buf)?
```
Fs ops need `std.sys.Fs` and fail `IoError` unless noted.

## 4. Process execution

```blood
let cmd = std.sys.command("sh"); std.sys.arg(mut cmd, "-c")
std.sys.arg(mut cmd, "printf 'out:%s' \"$$FOO\"; echo err >&2; exit 3")
std.sys.in_dir(mut cmd, "/tmp")
cmd.env = .Some(["FOO=bar", "HOME=/h"])     // overlays inherited env (PATH stays inherited!)
std.sys.timeout(mut cmd, 5_000_000_000u64) // ns
let out: std.sys.Output = try { std.sys.Process.run(cmd)? } // needs Process; fails IoError, Nonzero
    catch { std.sys.Nonzero { output } => output, std.sys.IoError { .. } => { return } }
// Output { status: Exit, stdout: str, stderr: str, timed_out: bool, elapsed_ms: u64 }
// Exit = Code{code:u8} | Signal{number:u8} | Unknown
```
- `Process.run_status(cmd)` fails only `IoError` (no `Nonzero`); wrap as
  `try std.sys.Process.run_status(cmd)`. Timeout via `std.sys.timeout(mut cmd, ns)` fails
  `std.sys.IoError { kind: .TimedOut, path: program }` (verified), not `Output.timed_out`.
- Env: `Command.env = .Some(Vec<str>)` overlays inherited env (verified `PATH` stayed while
  FOO/HOME overrode). Clear-env types (`RawCommand.env: Option<EnvMap>`, `spawn_stdin_raw`/
  `spawn_stdout_raw`/`run_raw_inherit`, `ChildEnv.clear()`, `EnvMap.empty()`) exist, not live-tested.
- Binary capture: `std.sys.run_bytes(cmd, limit) -> BytesOutput` (`status`, `stdout: Vec<u8>`,
  `stderr: Vec<u8>`, `truncated`, `timed_out`, `elapsed_ms`, `spawn`) fails `IoError`; verified
  PNG magic capture. Use same `Command` for `grim -t png -` (grim absent here; gdbus exists).
- Long-lived helper (`PipeChild` is linear — consume on every path, including early `?`):

```blood
let cmd = std.sys.command("/usr/bin/python3")
std.sys.arg(mut cmd, "-u"); std.sys.arg(mut cmd, "-c")
std.sys.arg(mut cmd, "import sys\nfor l in sys.stdin:\n sys.stdout.write('got:'+l); sys.stdout.flush()")
let child: std.sys.PipeChild = std.sys.spawn_stdin(cmd)?   // needs Process, fails IoError
let ok: bool = try {
    child.write_all("one\n")?
    let buf = std.bytes.Bytes.new()
    let _n: u64 = child.read_within(mut buf, 2_000_000_000u64)?  // ns timeout; appends to buf
    assert buf.to_str()? == "got:one\n"
    child.close_stdin(); true
} catch { err => { let _ = err; false } }
if ok { let out = child.close()?; let _ = out } else { child.abort() }
```
`spawn_io(cmd, SpawnOptions.piped()) -> IoChild` (`read_some`, `write_some`, `wait_within`,
`wait`, `abort`). Unix sockets verified (`needs { std.sys.Unix }` or `Host`, Libc for fd I/O):

```blood
let (a, b): (std.os.Fd, std.os.Fd) = std.sys.Unix.pair()?
defer std.os.close_quiet(move a); defer std.os.close_quiet(move b)
std.os.write_all(a, "ping")?
let buf: [u8; 16] = [0u8; 16]; let n: u64 = std.os.read(b, mut buf)?
let lfd = std.sys.Unix.listen("/tmp/bd.sock", 8i32)?
let cfd = std.sys.Unix.connect("/tmp/bd.sock")?
let sfd = std.sys.Unix.accept(lfd)?          // same service also pair_nonblocking, peer
```
`std.os.unix_*` wrappers return `Fd`/`UnixPeer` failing `Errno`. `Fd` is linear — close or
`defer std.os.close_quiet(move fd)`. `std.sys.Net` has TCP/UDP APIs.

## 5. Stdio JSON-lines, env, args, buffering

Recommended: `std.io.StdinLineReader` (verified multi-line, blank-line, malformed JSON, final
line without `\n`, empty-stdin EOF):

```blood
pub fn sink() needs { std.sys.Stdio } fails { std.sys.IoError, std.Malformed, std.io.TooLong } {
    let r = std.io.StdinLineReader.new(std.io.Options { max_line_bytes: 1_048_576u64, buffer_bytes: 8_192u64 })
    let out = std.io.StdoutWriter.with_capacity(65_536u64)
    loop {
        match r.next_line()? {               // Some(str) without newline; None on EOF
            .Some(line) => {
                let t: str = line.trim()
                if t.len == 0u64 { continue }
                let w = std.json.Writer.new()
                w.begin_object(); w.field_str("jsonrpc", "2.0"); w.end_object()
                out.write_str(w.finish())?
                out.write_byte(10u8)?
                out.flush()?                 // REQUIRED per response when stdout is a pipe
            },
            .None => break,                  // EOF ends loop
        }
    }
    out.finish()?
}
```
- `next_line_bytes()` -> `Option<Vec<u8>>`; errors `IoError`, `Malformed`, `TooLong`.
- Manual: `Stdio.read_in(mut b: Bytes) -> u64 fails IoError` appends a chunk, `0`=EOF, and
  **can return many lines per call** (11 KB/100 lines = 2 reads verified). Use
  `buf.consume(last_nl+1)` to keep the partial tail. `Bytes`: `.clear/.truncate/.consume(n)/
  .to_str()? (Malformed)/.to_str_range/.view_of/.push_str/.push_bytes/.push_byte`.
- `Stdio.write_out([u8]) fails IoError`; `write_out_or_broken_pipe([u8]) -> bool`;
  `eprintln(str)`; `write_err_bytes([u8])`. `StdoutWriter` buffers 64 KiB and needs
  `.flush()`/`.finish()?` — flush after each JSON line.
- Env/args: `std.sys.Env.var("KEY") -> Option<str>` (needs Env), `std.os.env(name) -> str
  fails NotFound`, `Env.vars()`, `std.os.args() -> Vec<str>` (needs Env), `arg_bytes/argv0_bytes`.

## 6. FFI essentials (Linux backend)

Manifest: `ffi: Ffi { symbols: [...] }` with exact C names for every symbol your own `extern
service` declares (`["open","read","write","close","ioctl","usleep","getpid", ...]`; trailing `*`
accepted). Missing symbols may pass `blood check` but fail `blood build` (`cannot resolve native
inputs` or linker `undefined symbol`). Native C: `linux: Link { c_sources: ["shim.c"] }` (or
`libs`, `include_dirs`, `c_flags`); `libs`/`lib_dirs`/`ld_flags` reject absolute paths, `-l:...`,
and paths outside the package.

```blood
@repr(C) struct InputId { bustype: u16, vendor: u16, product: u16, version: u16 }
@repr(C) struct UinputSetup { id: InputId, name: [u8; 80], ff_effects_max: u32 }
@repr(C) struct InputEvent { tv_sec: i64, tv_usec: i64, ev_type: u16, code: u16, value: i32 }

extern service UinputFfi {
    fn ioctl_val(fd: i32, request: u64, arg: u64) -> i32 fails { std.os.Errno } = "ioctl";
    fn ioctl_setup(fd: i32, request: u64, mut setup: UinputSetup) -> i32 fails { std.os.Errno } = "ioctl";
    fn write_event(fd: i32, ev: InputEvent, count: u64) -> i64 fails { std.os.Errno } = "write";
    fn usleep(us: u32) -> i32 = "usleep";
    fn getpid() -> i32 = "getpid";
}

priv fn open_uinput(fd: i32) -> i32 needs { UinputFfi } {
    let setup: UinputSetup = UinputSetup {
        id: InputId { bustype: 3u16, vendor: 1u16, product: 1u16, version: 1u16 },
        name: [0u8; 80], ff_effects_max: 0u32 }
    let rc = try { UinputFfi.ioctl_setup(fd, 0x405c5503u64, mut setup)? } catch { std.os.Errno { .. } => -1 }
    let ev = InputEvent { tv_sec: 0i64, tv_usec: 0i64, ev_type: 1u16, code: 2u16, value: 1i32 }
    let _ = try { UinputFfi.write_event(fd, ev, 24u64)? } catch { std.os.Errno { .. } => -1i64 }
    rc
}
pub fn main() -> u8 needs { std.sys.Stdio } {
    provide { UinputFfi } { let pid: i32 = UinputFfi.getpid(); let _ = open_uinput(-1i32); let _ = pid }
    0
}
```
Verified: `InputEvent` is 24 bytes (`std.mem.size_of<T>()` — bare `size_of` is unbound);
`getpid`, `gettimeofday(mut Timeval, tz: u64)`, `usleep`, `ioctl(fd, 0x5413, mut Winsize)`
compiled/ran; invalid fd ioctl returns `std.os.Errno`.

- **Struct pointer lowering**: flat `@repr(C)` params: bare `ev: S` -> `const S *`, `mut
  setup: S` -> `S *` (no `Ptr`/`Unsafe`). `fails { std.os.Errno }` turns negative results into
  thread errno failures; omit for raw returns (`getpid`, `usleep`).
- **Main wiring**: `main` with `needs { MyExtern }` fails `cannot provide ...: package does not
  declare capability .Unsafe`. Call inside explicit `provide { MyExtern } { ... }` in
  `main`/test (verified); helpers declare `needs { MyExtern }`. `std.ffi.Ptr/MutPtr/CStr` exist;
  `from_raw/read/write/arithmetic` need `provide { std.Unsafe }`. `cstr_static("...")` compiled
  for `CStr`; heap `CStr.from_str` needs Arena and fails on NUL.
- `std.os.Libc` exposes `open/open_cstr/open_bytes`, `read`, `write`, `pread`, `fstat`,
  `fsync`, `flock`, `fcntl/fcntl_ptr`, `ioctl(fd, req, ...mut SockValue)`, `poll`, `socket/
  connect/bind/listen/accept/...`, `unlink`, `rename`; helpers `std.os.open`, `open_bytes`,
  `read`, `write_all`, `close`, `read_file`, `unix_*`. Missing: `close` (use `std.os.close(move
  fd)`), `usleep/nanosleep` (use `std.time.sleep` or own extern), `getpid` (own extern).
  `Libc.ioctl` vararg is fixed to `SockValue` (128 bytes), so use own `extern ioctl` for
  uinput: `arg: u64` for value ioctls (`UI_SET_EVBIT`, `UI_DEV_CREATE`), `mut setup: T` for pointers.
- libXtst has `libXtst.so.6` but no `libXtst.so`, so `libs: ["Xtst","X11"]` fails link.
  Verified workaround: `c_sources` C shim using `dlopen("libXtst.so.6")` + `dlsym` for
  `XOpenDisplay`/`XTestFakeMotionEvent`/`XCloseDisplay`, exposed as one extern function (returned
  `-3` = libs loaded/no DISPLAY). With dev packages, `libs: ["Xtst","X11"]` works.

## 7. Time and sleep

```blood
// needs { std.sys.Clock }
let mono_ns: u64 = std.sys.Clock.now()          // monotonic ns (verified)
std.time.sleep(std.time.millis(40i64))          // verified elapsed >= 30ms
let timer = std.time.Timer.start(); std.time.sleep(std.time.nanos(10_000_000u64))
let ms: u64 = timer.elapsed_ms(); let ns: u64 = timer.elapsed_ns()
let wall_ns: i64 = std.time.wall_ns()
let ts = std.time.Timestamp { ns: wall_ns }
let rfc: str = std.time.format_rfc3339(ts)       // verified
let dt = std.time.utc(ts); let _ = std.time.format_date(dt.date); let _ = std.time.format_time(dt.time)
// local(ts)? needs Clock, fails IoError; parse_rfc3339/parse_date/format_datetime_utc exist
```
`std.sys.Clock.wall() -> Timestamp`, `Clock.sleep(Duration)`,
`std.tasks.sleep(Duration)` needs `Tasks` fails `Cancelled`. `Clock.now()/1_000_000` = ms.

## 8. Building, tests, layout

From package dir: `BLOOD_CPU=generic blood check`, `blood test`, and
`blood build --release -o blood-drive` (also `blood build . --release -o out` / `blood build
blood_drive.main -o out`; all verified). Size ~97 KB hello, ~213 KB stdio/json, ~1.7 MB with
http. `blood build` skips tests/sibling `*_tests.blood` batches; tests share the namespace and
call `priv fn` directly (verified). `bloodtrace` uses `blood build --release -o bloodtrace`.

Test gotcha: `test` blocks have no `needs` clause and **cannot** use
`provide { std.sys.Fs }` (bare service -> `unsupported construct: provide`). Use
`provide { std.sys.Host }` (Fs/Clock/Process/Net/Unix/Env/Stdio/Signals; not Libc),
`provide { std.sys.Host, std.os.Libc }`, or a specific layer. Run one:
`blood test 'bd_probe.my test'`.

## 9. Signals / graceful shutdown

EOF on stdin ends a stdio loop (verified). `std.sys.Signals` (`Live` needs `Process`; provide
via `std.sys.Host` or `Signals.Live`): `open([.Int, .Term]) -> SignalWatcher fails IoError`,
`wait(w, Option<u64> timeout_ns) -> Option<Signal> fails IoError`, `try_recv(w)`, `poll_fd(w)`,
`w.close()?`; `Signal { Int, Term, Hup, Quit, Usr1, Usr2 }`. `SignalWatcher` is linear.
Verified open -> wait(10ms) -> None -> close. `ignore_sigpipe_scoped()`/`SigpipeGuard` and
`write_out_or_broken_pipe` cover EPIPE. For Ctrl-C while blocked on stdin, poll stdin fd with
the signal watcher (`std.os.poll_batch`/`Libc.poll`/`std.sys.Poller`); no combined helper tested.

## 10. Secrets, env parsing, timestamps

- `pkg/config` (`blood pkg add config`, sigs inspected only): `dotenv.parse(text,label) ->
  Vec<Entry> fails Error`, `load_dotenv_file(path, optional) -> Snapshot`, `Loader`
  (`with_dotenv_file/with_toml_file/with_env_keys/with_env_prefixed/decode`), `Issue { key,
  kind, message, origin, secret: bool }` — built to keep secrets out of errors.
- Verified std dotenv parser: split lines, skip blank/`#`, `line.splitn("=", 2u64)`, trim
  key/value, strip surrounding `"` via `starts_with/ends_with` + `raw[1..len-1].clone()`, store
  in `Map<str,str>`; `std.sys.EnvMap.from/snapshot/get/set/unset`, `EnvPatch` exist too.
- Redaction: no universal std redactor; redact key names/suffixes (`_KEY`, `_TOKEN`, `_SECRET`,
  `PASSWORD`) before logging and never embed values in errors; `ClientError.describe` hides
  bodies/headers (http zeroizes them). `std.text.zeroize(mut s)` and
  `std.crypto.Wipe.wipe_in_place` scrub buffers.
- Log timestamps: `std.time.format_rfc3339(Timestamp { ns: std.time.wall_ns() })` / `Timer.elapsed_ms()` (verified).
## Gotchas

- `catch` must be exhaustive; `err => ...` binds the rest. `?` on `Option` requires an
  Option-returning fn; use `??` or match in `main`/`test`. `let mut` was removed (locals mutable
  unless borrowed); no `as` cast (`.to_u64()`); `$` interpolates, write `$$` for shell `$`.
- Affine values move (`.clone()` to duplicate). Linear values (`PipeChild`, `IoChild`, `Fd`,
  `SignalWatcher`, `WsConn`, `ReadPipeChild`, `FdLineReader`) must be consumed on every path.
