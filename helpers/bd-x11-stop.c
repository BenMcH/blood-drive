// bd-x11-stop — X11 double-Esc emergency stop helper for blood-drive.
//
// Grabs Escape globally on the X11 root window (XGrabKey). Two Escape presses
// within the window (default 1000 ms) execute `<blood-drive> stop`. Only works
// for native X11 clients; on Wayland it reaches XWayland only (see docs/OVERLAYS.md).
//
// Build: sh helpers/build-x11-stop.sh
// Usage: bd-x11-stop [--bin PATH] [--window-ms N] [--once] [--grab MODS?]
//   --bin PATH      executable invoked as `PATH stop` (default $BLOOD_DRIVE_STOP_BIN or blood-drive)
//   --window-ms N   max interval between the two Esc presses (default 1000)
//   --once          exit after triggering one stop
//   --help

#define _POSIX_C_SOURCE 200809L
#include <X11/XKBlib.h>
#include <X11/Xlib.h>
#include <X11/keysym.h>
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static int g_grab_error = 0;

static void on_signal(int sig) {
  (void)sig;
  g_stop = 1;
}

static int on_x_error(Display *dpy, XErrorEvent *ev) {
  (void)dpy;
  (void)ev;
  g_grab_error = 1;
  return 0;
}

static long long mono_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (long long)ts.tv_sec * 1000LL + (long long)(ts.tv_nsec / 1000000L);
}

static void trigger_stop(const char *bin) {
  pid_t pid = fork();
  if (pid == 0) {
    execlp(bin, bin, "stop", (char *)NULL);
    fprintf(stderr, "bd-x11-stop: could not exec %s: %s\n", bin, strerror(errno));
    _exit(127);
  } else if (pid < 0) {
    fprintf(stderr, "bd-x11-stop: fork failed: %s\n", strerror(errno));
    return;
  }
  int status = 0;
  while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
}

int main(int argc, char **argv) {
  const char *bin = getenv("BLOOD_DRIVE_STOP_BIN");
  if (!bin || !*bin) bin = "blood-drive";
  long long window_ms = 1000;
  int once = 0;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--bin") == 0 && i + 1 < argc) {
      bin = argv[++i];
    } else if (strcmp(argv[i], "--window-ms") == 0 && i + 1 < argc) {
      window_ms = atoll(argv[++i]);
      if (window_ms < 50) window_ms = 50;
    } else if (strcmp(argv[i], "--once") == 0) {
      once = 1;
    } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
      printf("usage: bd-x11-stop [--bin PATH] [--window-ms N] [--once]\n");
      return 0;
    } else {
      fprintf(stderr, "bd-x11-stop: unknown option: %s\n", argv[i]);
      return 2;
    }
  }
  Display *dpy = XOpenDisplay(NULL);
  if (!dpy) {
    fprintf(stderr, "bd-x11-stop: cannot open X11 display (DISPLAY is unset or unreachable)\n");
    return 1;
  }
  int screen = DefaultScreen(dpy);
  Window root = RootWindow(dpy, screen);
  KeyCode esc = XKeysymToKeycode(dpy, XK_Escape);
  if (!esc) {
    fprintf(stderr, "bd-x11-stop: no keycode for Escape\n");
    XCloseDisplay(dpy);
    return 1;
  }
  Bool detectable = False;
  XkbSetDetectableAutoRepeat(dpy, True, &detectable);
  XSetErrorHandler(on_x_error);
  XSelectInput(dpy, root, KeyPressMask | KeyReleaseMask);
  XGrabKey(dpy, esc, AnyModifier, root, True, GrabModeAsync, GrabModeAsync);
  XSync(dpy, False);
  if (g_grab_error) {
    fprintf(stderr, "bd-x11-stop: could not grab Escape (another client owns it)\n");
    XCloseDisplay(dpy);
    return 1;
  }
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  signal(SIGCHLD, SIG_IGN);
  fprintf(stderr, "bd-x11-stop: double-Esc (%lld ms) will run `%s stop`\n", window_ms, bin);
  long long first_ms = 0;
  int key_down = 0;
  while (!g_stop) {
    while (XPending(dpy) > 0) {
      XEvent ev;
      XNextEvent(dpy, &ev);
      if (ev.type == KeyPress) {
        if (ev.xkey.keycode != esc) continue;
        if (key_down) continue; /* autorepeat suppression */
        key_down = 1;
        long long now = mono_ms();
        if (first_ms > 0 && now - first_ms <= window_ms) {
          first_ms = 0;
          trigger_stop(bin);
          if (once) {
            g_stop = 1;
            break;
          }
        } else {
          first_ms = now;
        }
      } else if (ev.type == KeyRelease) {
        if (ev.xkey.keycode == esc) key_down = 0;
      }
    }
    if (g_stop) break;
    struct pollfd pfd;
    pfd.fd = ConnectionNumber(dpy);
    pfd.events = POLLIN;
    pfd.revents = 0;
    int rc = poll(&pfd, 1, 100);
    if (rc < 0 && errno != EINTR) break;
    if (rc > 0 && (pfd.revents & (POLLERR | POLLHUP))) break;
  }
  XUngrabKey(dpy, esc, AnyModifier, root);
  XSync(dpy, False);
  XCloseDisplay(dpy);
  return 0;
}
