#!/usr/bin/env python3
"""Record newly appearing /dev/input/event* devices (root) for uinput tests."""
import glob, os, select, struct, sys, time
dur = float(sys.argv[1]) if len(sys.argv) > 1 else 5
fds = {}
end = time.time() + dur
try:
    while time.time() < end:
        cur = set(glob.glob("/dev/input/event*"))
        for p in list(fds):
            if p not in cur or not os.path.exists(p):
                try:
                    os.close(fds[p])
                except OSError:
                    pass
                del fds[p]
        for p in cur:
            if p not in fds:
                try:
                    fds[p] = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
                    print("OPEN", p, flush=True)
                except OSError:
                    pass
        if fds:
            r, _, _ = select.select(list(fds.values()), [], [], 0.03)
            for fd in r:
                p = [k for k, v in fds.items() if v == fd]
                if not p:
                    continue
                try:
                    while True:
                        data = os.read(fd, 24)
                        if len(data) != 24:
                            break
                        sec, usec, typ, code, val = struct.unpack("qqHHi", data)
                        name = {0: "SYN", 1: "KEY", 2: "REL", 3: "ABS"}.get(typ, str(typ))
                        print("%s %s code=%d val=%d" % (p[0], name, code, val), flush=True)
                except BlockingIOError:
                    pass
                except OSError:
                    pass
        else:
            time.sleep(0.02)
finally:
    for fd in fds.values():
        try:
            os.close(fd)
        except OSError:
            pass
