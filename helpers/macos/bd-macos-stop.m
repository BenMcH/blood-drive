// bd-macos-stop — macOS global double-Esc emergency stop helper for blood-drive.
//
// Uses a CGEventTap on keyDown Escape; two Esc presses within 1 second run
// `<blood-drive> stop`. Requires Accessibility permission (and may also require
// Input Monitoring depending on macOS version); grant it to the terminal/app
// that launches this helper, then relaunch. This helper is unverified on real
// macOS hardware in this repository (see docs/OVERLAYS.md).
//
// Build on macOS (Xcode Command Line Tools):
//   clang -O2 -fobjc-arc -Wall -Wextra -o bd-macos-stop bd-macos-stop.m \
//     -framework Cocoa -framework ApplicationServices -framework CoreGraphics -framework Foundation
//
// Usage: bd-macos-stop [--bin PATH] [--window-ms N] [--once]

#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>

#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static const char *g_bin = "blood-drive";
static long long g_window_ms = 1000;
static int g_once = 0;
static int g_triggered = 0;
static double g_last_esc = 0.0;

static double mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1000000.0;
}

static void trigger_stop(void) {
    pid_t pid = fork();
    if (pid == 0) {
        execlp(g_bin, g_bin, "stop", (char *)NULL);
        fprintf(stderr, "bd-macos-stop: could not exec %s: %s\n", g_bin, strerror(errno));
        _exit(127);
    } else if (pid > 0) {
        int status = 0;
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    }
    g_triggered++;
}

static CGEventRef event_callback(CGEventTapProxy proxy, CGEventType type, CGEventRef event, void *refcon) {
    (void)proxy;
    (void)refcon;
    if (type == kCGEventTapDisabledByTimeout || type == kCGEventTapDisabledByUserInput) {
        return event;
    }
    if (type == kCGEventKeyDown) {
        int64_t keycode = CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode);
        int64_t autorepeat = CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat);
        if (keycode == 53 && !autorepeat) {
            double now = mono_ms();
            if (g_last_esc > 0.0 && now - g_last_esc <= (double)g_window_ms) {
                g_last_esc = 0.0;
                trigger_stop();
                if (g_once) g_stop = 1;
            } else {
                g_last_esc = now;
            }
        }
    }
    return event;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--bin") == 0 && i + 1 < argc) {
                g_bin = argv[++i];
            } else if (strcmp(argv[i], "--window-ms") == 0 && i + 1 < argc) {
                g_window_ms = atoll(argv[++i]);
                if (g_window_ms < 50) g_window_ms = 50;
            } else if (strcmp(argv[i], "--once") == 0) {
                g_once = 1;
            } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
                printf("usage: bd-macos-stop [--bin PATH] [--window-ms N] [--once]\n");
                return 0;
            } else {
                fprintf(stderr, "bd-macos-stop: unknown option: %s\n", argv[i]);
                return 2;
            }
        }
        if (!AXIsProcessTrusted()) {
            fprintf(stderr, "bd-macos-stop: Accessibility permission required (System Settings -> Privacy & Security -> Accessibility; also allow Input Monitoring if prompted), then relaunch\n");
            return 3;
        }
        CFMachPortRef tap = CGEventTapCreate(kCGSessionEventTap, kCGHeadInsertEventTap,
                                             kCGEventTapOptionDefault,
                                             CGEventMaskBit(kCGEventKeyDown),
                                             event_callback, NULL);
        if (!tap) {
            fprintf(stderr, "bd-macos-stop: could not create event tap (grant Accessibility/Input Monitoring and relaunch)\n");
            return 3;
        }
        CFRunLoopSourceRef source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0);
        CFRunLoopAddSource(CFRunLoopGetCurrent(), source, kCFRunLoopCommonModes);
        CGEventTapEnable(tap, true);
        signal(SIGINT, on_signal);
        signal(SIGTERM, on_signal);
        signal(SIGCHLD, SIG_IGN);
        fprintf(stderr, "bd-macos-stop: double-Esc (%lld ms) will run `%s stop`\n", g_window_ms, g_bin);
        while (!g_stop) {
            @autoreleasepool {
                CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.2, false);
            }
        }
        CFRunLoopRemoveSource(CFRunLoopGetCurrent(), source, kCFRunLoopCommonModes);
        CFRelease(source);
        CFRelease(tap);
        return 0;
    }
}
