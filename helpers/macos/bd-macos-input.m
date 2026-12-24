// bd-macos-input — native macOS input and Accessibility helper for blood-drive.
//
// Build on macOS (Xcode Command Line Tools):
//   clang -O2 -Wall -Wextra -o bd-macos-input bd-macos-input.m \
//     -framework ApplicationServices -framework CoreGraphics -framework Foundation
//
// Requires Accessibility permission (System Settings -> Privacy & Security ->
// Accessibility) for synthetic input and for reading the AX tree.
//
// Commands:
//   status [json]                       report Accessibility trust
//   move <x> <y>                        absolute pointer move in global pixels
//   click <x> <y> <left|right|middle> [count]
//   drag <x1> <y1> <x2> <y2> <button> [duration_ms]
//   scroll <dx> <dy> [x y]              positive dy scrolls down, positive dx right
//   type <text>                         Unicode text via CGEventKeyboardSetUnicodeString
//   key <combo>                         e.g. "cmd+shift+4", "ctrl+c", "enter"
//   ax [max_depth]                      frontmost app AX tree as JSON (depth 1..8)

#import <ApplicationServices/ApplicationServices.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>

#include <ctype.h>
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void usage(void) {
    fprintf(stderr,
            "usage: bd-macos-input status\n"
            "       bd-macos-input move x y\n"
            "       bd-macos-input click x y left|right|middle [count]\n"
            "       bd-macos-input drag x1 y1 x2 y2 left|right|middle [duration_ms]\n"
            "       bd-macos-input scroll dx dy [x y]\n"
            "       bd-macos-input type text\n"
            "       bd-macos-input key combo\n"
            "       bd-macos-input ax [max_depth]\n");
}

static int parse_double_arg(const char *label, const char *s, double *out) {
    if (!s || !*s) {
        fprintf(stderr, "bd-macos-input: missing %s\n", label);
        return 0;
    }
    char *end = NULL;
    errno = 0;
    double v = strtod(s, &end);
    if (end == s || *end != '\0' || errno == ERANGE) {
        fprintf(stderr, "bd-macos-input: invalid %s: %s\n", label, s);
        return 0;
    }
    *out = v;
    return 1;
}

static int parse_long_arg(const char *label, const char *s, long *out) {
    if (!s || !*s) {
        fprintf(stderr, "bd-macos-input: missing %s\n", label);
        return 0;
    }
    char *end = NULL;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (end == s || *end != '\0' || errno == ERANGE) {
        fprintf(stderr, "bd-macos-input: invalid %s: %s\n", label, s);
        return 0;
    }
    *out = v;
    return 1;
}

static int parse_mouse_button(const char *s, CGMouseButton *button, CGEventType *down,
                              CGEventType *up, CGEventType *drag) {
    if (!s) return 0;
    if (strcmp(s, "left") == 0) {
        *button = kCGMouseButtonLeft;
        *down = kCGEventLeftMouseDown;
        *up = kCGEventLeftMouseUp;
        *drag = kCGEventLeftMouseDragged;
        return 1;
    }
    if (strcmp(s, "right") == 0) {
        *button = kCGMouseButtonRight;
        *down = kCGEventRightMouseDown;
        *up = kCGEventRightMouseUp;
        *drag = kCGEventRightMouseDragged;
        return 1;
    }
    if (strcmp(s, "middle") == 0) {
        *button = kCGMouseButtonCenter;
        *down = kCGEventOtherMouseDown;
        *up = kCGEventOtherMouseUp;
        *drag = kCGEventOtherMouseDragged;
        return 1;
    }
    fprintf(stderr, "bd-macos-input: unknown button: %s\n", s);
    return 0;
}

static CGEventSourceRef new_event_source(void) {
    CGEventSourceRef src = CGEventSourceCreate(kCGEventSourceStateHIDSystemState);
    if (!src) {
        src = CGEventSourceCreate(kCGEventSourceStateCombinedSessionState);
    }
    return src;
}

static void post_mouse_move(CGEventSourceRef src, double x, double y) {
    CGEventRef ev = CGEventCreateMouseEvent(src, kCGEventMouseMoved,
                                            CGPointMake(x, y), kCGMouseButtonLeft);
    if (ev) {
        CGEventPost(kCGHIDEventTap, ev);
        CFRelease(ev);
    }
    usleep(8000);
}

static int cmd_move(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "bd-macos-input: move needs x y\n");
        return 2;
    }
    double x = 0.0, y = 0.0;
    if (!parse_double_arg("x", argv[0], &x) || !parse_double_arg("y", argv[1], &y)) return 2;
    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    post_mouse_move(src, x, y);
    CFRelease(src);
    return 0;
}

static int cmd_click(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "bd-macos-input: click needs x y button [count]\n");
        return 2;
    }
    double x = 0.0, y = 0.0;
    if (!parse_double_arg("x", argv[0], &x) || !parse_double_arg("y", argv[1], &y)) return 2;
    CGMouseButton button;
    CGEventType down, up, drag;
    if (!parse_mouse_button(argv[2], &button, &down, &up, &drag)) return 2;
    long count = 1;
    if (argc >= 4) {
        if (!parse_long_arg("count", argv[3], &count)) return 2;
    }
    if (count < 1) count = 1;
    if (count > 3) count = 3;
    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    CGPoint pt = CGPointMake(x, y);
    post_mouse_move(src, x, y);
    for (long i = 1; i <= count; i++) {
        CGEventRef d = CGEventCreateMouseEvent(src, down, pt, button);
        if (d) {
            CGEventSetIntegerValueField(d, kCGMouseEventClickState, i);
            CGEventPost(kCGHIDEventTap, d);
            CFRelease(d);
        }
        usleep(15000);
        CGEventRef u = CGEventCreateMouseEvent(src, up, pt, button);
        if (u) {
            CGEventSetIntegerValueField(u, kCGMouseEventClickState, i);
            CGEventPost(kCGHIDEventTap, u);
            CFRelease(u);
        }
        if (i < count) usleep(35000);
    }
    CFRelease(src);
    return 0;
}

static int cmd_drag(int argc, char **argv) {
    if (argc < 5) {
        fprintf(stderr, "bd-macos-input: drag needs x1 y1 x2 y2 button [duration_ms]\n");
        return 2;
    }
    double x1 = 0.0, y1 = 0.0, x2 = 0.0, y2 = 0.0;
    if (!parse_double_arg("x1", argv[0], &x1) || !parse_double_arg("y1", argv[1], &y1) ||
        !parse_double_arg("x2", argv[2], &x2) || !parse_double_arg("y2", argv[3], &y2)) return 2;
    CGMouseButton button;
    CGEventType down, up, drag;
    if (!parse_mouse_button(argv[4], &button, &down, &up, &drag)) return 2;
    long duration_ms = 350;
    if (argc >= 6) {
        if (!parse_long_arg("duration_ms", argv[5], &duration_ms)) return 2;
    }
    if (duration_ms < 0) duration_ms = 0;
    if (duration_ms > 3000) duration_ms = 3000;
    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    CGPoint p1 = CGPointMake(x1, y1);
    post_mouse_move(src, x1, y1);
    CGEventRef d = CGEventCreateMouseEvent(src, down, p1, button);
    if (d) {
        CGEventSetIntegerValueField(d, kCGMouseEventClickState, 1);
        CGEventPost(kCGHIDEventTap, d);
        CFRelease(d);
    }
    usleep(25000);
    int steps = (int)(duration_ms / 15);
    if (steps < 8) steps = 8;
    if (steps > 60) steps = 60;
    useconds_t step_us = duration_ms > 0 ? (useconds_t)((duration_ms * 1000) / steps) : 1500;
    for (int i = 1; i <= steps; i++) {
        double t = (double)i / (double)steps;
        CGPoint p = CGPointMake(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t);
        CGEventRef mv = CGEventCreateMouseEvent(src, drag, p, button);
        if (mv) {
            CGEventPost(kCGHIDEventTap, mv);
            CFRelease(mv);
        }
        usleep(step_us);
    }
    CGEventRef u = CGEventCreateMouseEvent(src, up, CGPointMake(x2, y2), button);
    if (u) {
        CGEventSetIntegerValueField(u, kCGMouseEventClickState, 1);
        CGEventPost(kCGHIDEventTap, u);
        CFRelease(u);
    }
    usleep(20000);
    CFRelease(src);
    return 0;
}

static int cmd_scroll(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "bd-macos-input: scroll needs dx dy [x y]\n");
        return 2;
    }
    double dx = 0.0, dy = 0.0;
    if (!parse_double_arg("dx", argv[0], &dx) || !parse_double_arg("dy", argv[1], &dy)) return 2;
    double x = 0.0, y = 0.0;
    int have_pos = 0;
    if (argc >= 4) {
        if (!parse_double_arg("x", argv[2], &x) || !parse_double_arg("y", argv[3], &y)) return 2;
        have_pos = 1;
    }
    int steps_x = (int)llround(fabs(dx));
    int steps_y = (int)llround(fabs(dy));
    if (steps_x > 30) steps_x = 30;
    if (steps_y > 30) steps_y = 30;
    // Model: positive dy scrolls down, positive dx scrolls right. CoreGraphics
    // line-wheel deltas are positive for up/left.
    int32_t wy = dy > 0.0 ? -steps_y : (dy < 0.0 ? steps_y : 0);
    int32_t wx = dx > 0.0 ? -steps_x : (dx < 0.0 ? steps_x : 0);

    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    if (have_pos) post_mouse_move(src, x, y);
    if (wy != 0 || wx != 0) {
        CGEventRef ev = CGEventCreateScrollWheelEvent(src, kCGScrollEventUnitLine, 2, wy, wx);
        if (ev) {
            CGEventPost(kCGHIDEventTap, ev);
            CFRelease(ev);
        }
        usleep(12000);
    }
    CFRelease(src);
    return 0;
}

static int decode_utf8(const unsigned char *s, size_t len, size_t *i, uint32_t *out) {
    if (*i >= len) return 0;
    unsigned char c = s[*i];
    if (c < 0x80) {
        *out = c;
        *i += 1;
        return 1;
    }
    int extra = 0;
    uint32_t v = 0;
    if ((c & 0xE0) == 0xC0) {
        extra = 1;
        v = c & 0x1F;
    } else if ((c & 0xF0) == 0xE0) {
        extra = 2;
        v = c & 0x0F;
    } else if ((c & 0xF8) == 0xF0) {
        extra = 3;
        v = c & 0x07;
    } else {
        return 0;
    }
    if (*i + (size_t)extra >= len) return 0;
    for (int k = 1; k <= extra; k++) {
        unsigned char cc = s[*i + (size_t)k];
        if ((cc & 0xC0) != 0x80) return 0;
        v = (v << 6) | (cc & 0x3F);
    }
    *i += (size_t)extra + 1;
    *out = v;
    return 1;
}

static void post_keycode(CGEventSourceRef src, CGKeyCode code, CGEventFlags flags) {
    CGEventRef down = CGEventCreateKeyboardEvent(src, code, true);
    if (down) {
        CGEventSetFlags(down, flags);
        CGEventPost(kCGHIDEventTap, down);
        CFRelease(down);
    }
    usleep(9000);
    CGEventRef up = CGEventCreateKeyboardEvent(src, code, false);
    if (up) {
        CGEventSetFlags(up, flags);
        CGEventPost(kCGHIDEventTap, up);
        CFRelease(up);
    }
    usleep(9000);
}

static int post_unicode_scalar(CGEventSourceRef src, uint32_t cp) {
    UniChar units[2];
    UniCharCount n = 0;
    if (cp <= 0xFFFF) {
        units[0] = (UniChar)cp;
        n = 1;
    } else if (cp <= 0x10FFFF) {
        uint32_t v = cp - 0x10000;
        units[0] = (UniChar)(0xD800 + (v >> 10));
        units[1] = (UniChar)(0xDC00 + (v & 0x3FF));
        n = 2;
    } else {
        return 0;
    }
    CGEventRef down = CGEventCreateKeyboardEvent(src, 0, true);
    if (!down) return 0;
    CGEventSetFlags(down, 0);
    CGEventKeyboardSetUnicodeString(down, n, units);
    CGEventPost(kCGHIDEventTap, down);
    CFRelease(down);
    usleep(2200);
    CGEventRef up = CGEventCreateKeyboardEvent(src, 0, false);
    if (up) {
        CGEventSetFlags(up, 0);
        CGEventPost(kCGHIDEventTap, up);
        CFRelease(up);
    }
    usleep(2200);
    return 1;
}

static int cmd_type(int argc, char **argv) {
    if (argc < 1) {
        fprintf(stderr, "bd-macos-input: type needs text\n");
        return 2;
    }
    const unsigned char *text = (const unsigned char *)argv[0];
    size_t len = strlen((const char *)text);
    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    size_t i = 0;
    int ok = 1;
    while (i < len) {
        uint32_t cp = 0;
        if (!decode_utf8(text, len, &i, &cp)) {
            fprintf(stderr, "bd-macos-input: invalid UTF-8 in text\n");
            ok = 0;
            break;
        }
        if (cp == '\n' || cp == '\r') {
            post_keycode(src, 36, 0);
        } else if (cp == '\t') {
            post_keycode(src, 48, 0);
        } else if (!post_unicode_scalar(src, cp)) {
            fprintf(stderr, "bd-macos-input: invalid Unicode code point\n");
            ok = 0;
            break;
        }
    }
    CFRelease(src);
    return ok ? 0 : 2;
}

static char *trim_inplace(char *s) {
    if (!s) return s;
    while (*s && isspace((unsigned char)*s)) s++;
    size_t n = strlen(s);
    while (n > 0 && isspace((unsigned char)s[n - 1])) s[--n] = '\0';
    return s;
}

static void lowercase_copy(const char *in, char *out, size_t out_size) {
    if (out_size == 0) return;
    size_t i = 0;
    for (; in && in[i] && i + 1 < out_size; i++) {
        out[i] = (char)tolower((unsigned char)in[i]);
    }
    out[i] = '\0';
}

static int modifier_flag(const char *name, CGEventFlags *flag) {
    char lower[64];
    lowercase_copy(name, lower, sizeof(lower));
    if (strcmp(lower, "cmd") == 0 || strcmp(lower, "command") == 0 ||
        strcmp(lower, "meta") == 0 || strcmp(lower, "super") == 0 ||
        strcmp(lower, "win") == 0) {
        *flag = kCGEventFlagMaskCommand;
        return 1;
    }
    if (strcmp(lower, "ctrl") == 0 || strcmp(lower, "control") == 0 ||
        strcmp(lower, "primary") == 0) {
        *flag = kCGEventFlagMaskControl;
        return 1;
    }
    if (strcmp(lower, "alt") == 0 || strcmp(lower, "option") == 0) {
        *flag = kCGEventFlagMaskAlternate;
        return 1;
    }
    if (strcmp(lower, "shift") == 0) {
        *flag = kCGEventFlagMaskShift;
        return 1;
    }
    if (strcmp(lower, "fn") == 0) {
        *flag = kCGEventFlagMaskSecondaryFn;
        return 1;
    }
    return 0;
}

static int keycode_for_token(const char *token, CGKeyCode *code, CGEventFlags *extra_flags) {
    char lower[64];
    lowercase_copy(token, lower, sizeof(lower));
    if (token[0] && !token[1]) {
        char c = token[0];
        if (c >= 'A' && c <= 'Z') {
            *extra_flags |= kCGEventFlagMaskShift;
            c = (char)(c - 'A' + 'a');
        }
        switch (c) {
            case 'a': *code = 0; return 1;
            case 's': *code = 1; return 1;
            case 'd': *code = 2; return 1;
            case 'f': *code = 3; return 1;
            case 'h': *code = 4; return 1;
            case 'g': *code = 5; return 1;
            case 'z': *code = 6; return 1;
            case 'x': *code = 7; return 1;
            case 'c': *code = 8; return 1;
            case 'v': *code = 9; return 1;
            case 'b': *code = 11; return 1;
            case 'q': *code = 12; return 1;
            case 'w': *code = 13; return 1;
            case 'e': *code = 14; return 1;
            case 'r': *code = 15; return 1;
            case 'y': *code = 16; return 1;
            case 't': *code = 17; return 1;
            case '1': *code = 18; return 1;
            case '2': *code = 19; return 1;
            case '3': *code = 20; return 1;
            case '4': *code = 21; return 1;
            case '6': *code = 22; return 1;
            case '5': *code = 23; return 1;
            case '=': *code = 24; return 1;
            case '9': *code = 25; return 1;
            case '7': *code = 26; return 1;
            case '-': *code = 27; return 1;
            case '8': *code = 28; return 1;
            case '0': *code = 29; return 1;
            case ']': *code = 30; return 1;
            case 'o': *code = 31; return 1;
            case 'u': *code = 32; return 1;
            case '[': *code = 33; return 1;
            case 'i': *code = 34; return 1;
            case 'p': *code = 35; return 1;
            case 'l': *code = 37; return 1;
            case 'j': *code = 38; return 1;
            case '\'': *code = 39; return 1;
            case 'k': *code = 40; return 1;
            case ';': *code = 41; return 1;
            case '\\': *code = 42; return 1;
            case ',': *code = 43; return 1;
            case '/': *code = 44; return 1;
            case 'n': *code = 45; return 1;
            case 'm': *code = 46; return 1;
            case '.': *code = 47; return 1;
            case '`': *code = 50; return 1;
            case ' ': *code = 49; return 1;
            default: break;
        }
    }
    if (strcmp(lower, "enter") == 0 || strcmp(lower, "return") == 0) { *code = 36; return 1; }
    if (strcmp(lower, "tab") == 0) { *code = 48; return 1; }
    if (strcmp(lower, "space") == 0) { *code = 49; return 1; }
    if (strcmp(lower, "backspace") == 0) { *code = 51; return 1; }
    if (strcmp(lower, "delete") == 0 || strcmp(lower, "del") == 0 ||
        strcmp(lower, "forwarddelete") == 0) { *code = 117; return 1; }
    if (strcmp(lower, "esc") == 0 || strcmp(lower, "escape") == 0) { *code = 53; return 1; }
    if (strcmp(lower, "home") == 0) { *code = 115; return 1; }
    if (strcmp(lower, "end") == 0) { *code = 119; return 1; }
    if (strcmp(lower, "pageup") == 0 || strcmp(lower, "pgup") == 0) { *code = 116; return 1; }
    if (strcmp(lower, "pagedown") == 0 || strcmp(lower, "pgdn") == 0) { *code = 121; return 1; }
    if (strcmp(lower, "left") == 0) { *code = 123; return 1; }
    if (strcmp(lower, "right") == 0) { *code = 124; return 1; }
    if (strcmp(lower, "down") == 0) { *code = 125; return 1; }
    if (strcmp(lower, "up") == 0) { *code = 126; return 1; }
    if (strcmp(lower, "minus") == 0) { *code = 27; return 1; }
    if (strcmp(lower, "equal") == 0) { *code = 24; return 1; }
    if (strcmp(lower, "comma") == 0) { *code = 43; return 1; }
    if (strcmp(lower, "period") == 0 || strcmp(lower, "dot") == 0) { *code = 47; return 1; }
    if (strcmp(lower, "slash") == 0) { *code = 44; return 1; }
    if (strcmp(lower, "backslash") == 0) { *code = 42; return 1; }
    if (strcmp(lower, "semicolon") == 0) { *code = 41; return 1; }
    if (strcmp(lower, "apostrophe") == 0 || strcmp(lower, "quote") == 0) { *code = 39; return 1; }
    if (strcmp(lower, "grave") == 0 || strcmp(lower, "backtick") == 0) { *code = 50; return 1; }
    if (strcmp(lower, "leftbracket") == 0 || strcmp(lower, "bracketleft") == 0) { *code = 33; return 1; }
    if (strcmp(lower, "rightbracket") == 0 || strcmp(lower, "bracketright") == 0) { *code = 30; return 1; }
    if (strcmp(lower, "plus") == 0) { *code = 24; *extra_flags |= kCGEventFlagMaskShift; return 1; }
    if (strcmp(lower, "underscore") == 0) { *code = 27; *extra_flags |= kCGEventFlagMaskShift; return 1; }
    if (lower[0] == 'f' && isdigit((unsigned char)lower[1])) {
        int n = atoi(lower + 1);
        static const struct { int n; CGKeyCode code; } fkeys[] = {
            {1, 122}, {2, 120}, {3, 99}, {4, 118}, {5, 96}, {6, 97}, {7, 98},
            {8, 100}, {9, 101}, {10, 109}, {11, 103}, {12, 111}, {13, 105},
            {14, 107}, {15, 113}, {16, 106}, {17, 64}, {18, 79}, {19, 80}, {20, 90},
        };
        for (size_t i = 0; i < sizeof(fkeys) / sizeof(fkeys[0]); i++) {
            if (fkeys[i].n == n) {
                *code = fkeys[i].code;
                return 1;
            }
        }
    }
    return 0;
}

static int cmd_key(int argc, char **argv) {
    if (argc < 1) {
        fprintf(stderr, "bd-macos-input: key needs a combo\n");
        return 2;
    }
    char *copy = strdup(argv[0]);
    if (!copy) {
        fprintf(stderr, "bd-macos-input: out of memory\n");
        return 1;
    }
    CGEventFlags flags = 0;
    CGEventFlags extra = 0;
    CGKeyCode keycode = 0;
    int have_key = 0;
    char *save = NULL;
    char *tok = strtok_r(copy, "+", &save);
    while (tok) {
        char *part = trim_inplace(tok);
        if (*part) {
            CGEventFlags mod = 0;
            if (modifier_flag(part, &mod)) {
                flags |= mod;
            } else {
                CGKeyCode code = 0;
                if (!keycode_for_token(part, &code, &extra)) {
                    fprintf(stderr, "bd-macos-input: unsupported key: %s\n", part);
                    free(copy);
                    return 2;
                }
                if (have_key) {
                    fprintf(stderr, "bd-macos-input: key combo needs a single non-modifier key: %s\n", argv[0]);
                    free(copy);
                    return 2;
                }
                keycode = code;
                have_key = 1;
            }
        }
        tok = strtok_r(NULL, "+", &save);
    }
    free(copy);
    if (!have_key) {
        fprintf(stderr, "bd-macos-input: key combo has no key: %s\n", argv[0]);
        return 2;
    }
    flags |= extra;
    CGEventSourceRef src = new_event_source();
    if (!src) {
        fprintf(stderr, "bd-macos-input: could not create event source\n");
        return 1;
    }
    CGEventRef down = CGEventCreateKeyboardEvent(src, keycode, true);
    if (down) {
        CGEventSetFlags(down, flags);
        CGEventPost(kCGHIDEventTap, down);
        CFRelease(down);
    }
    usleep(12000);
    CGEventRef up = CGEventCreateKeyboardEvent(src, keycode, false);
    if (up) {
        CGEventSetFlags(up, flags);
        CGEventPost(kCGHIDEventTap, up);
        CFRelease(up);
    }
    usleep(12000);
    CFRelease(src);
    return 0;
}

static char *cfstring_to_utf8(CFTypeRef ref) {
    if (!ref || CFGetTypeID(ref) != CFStringGetTypeID()) return NULL;
    CFStringRef s = (CFStringRef)ref;
    CFIndex len = CFStringGetLength(s);
    CFIndex max = CFStringGetMaximumSizeForEncoding(len, kCFStringEncodingUTF8) + 1;
    if (max <= 0) return NULL;
    char *buf = (char *)malloc((size_t)max);
    if (!buf) return NULL;
    if (!CFStringGetCString(s, buf, max, kCFStringEncodingUTF8)) buf[0] = '\0';
    return buf;
}

static void print_json_string(const char *s) {
    putchar('"');
    if (s) {
        for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
            unsigned char c = *p;
            switch (c) {
                case '"': fputs("\\\"", stdout); break;
                case '\\': fputs("\\\\", stdout); break;
                case '\b': fputs("\\b", stdout); break;
                case '\f': fputs("\\f", stdout); break;
                case '\n': fputs("\\n", stdout); break;
                case '\r': fputs("\\r", stdout); break;
                case '\t': fputs("\\t", stdout); break;
                default:
                    if (c < 0x20) {
                        printf("\\u%04x", (unsigned)c);
                    } else {
                        putchar(c);
                    }
            }
        }
    }
    putchar('"');
}

static void print_ax_string_attr(AXUIElementRef el, CFStringRef attr) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(el, attr, &value) == kAXErrorSuccess && value) {
        char *s = cfstring_to_utf8(value);
        if (s) {
            print_json_string(s);
            free(s);
        } else {
            print_json_string("");
        }
        CFRelease(value);
    } else {
        print_json_string("");
    }
}

static int copy_ax_point(AXUIElementRef el, CFStringRef attr, CGPoint *out) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(el, attr, &value) != kAXErrorSuccess || !value) return 0;
    int ok = 0;
    if (CFGetTypeID(value) == AXValueGetTypeID()) {
        ok = AXValueGetValue((AXValueRef)value, kAXValueTypeCGPoint, out) ? 1 : 0;
    }
    CFRelease(value);
    return ok;
}

static int copy_ax_size(AXUIElementRef el, CFStringRef attr, CGSize *out) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(el, attr, &value) != kAXErrorSuccess || !value) return 0;
    int ok = 0;
    if (CFGetTypeID(value) == AXValueGetTypeID()) {
        ok = AXValueGetValue((AXValueRef)value, kAXValueTypeCGSize, out) ? 1 : 0;
    }
    CFRelease(value);
    return ok;
}

static const int AX_MAX_NODES = 2000;
static int ax_nodes_emitted = 0;

static void ax_dump_element(AXUIElementRef el, int depth, int max_depth) {
    if (!el || ax_nodes_emitted >= AX_MAX_NODES) {
        fputs("null", stdout);
        return;
    }
    ax_nodes_emitted++;
    fputs("{", stdout);
    fputs("\"role\":", stdout);
    print_ax_string_attr(el, kAXRoleAttribute);
    fputs(",\"title\":", stdout);
    print_ax_string_attr(el, kAXTitleAttribute);
    fputs(",\"position\":", stdout);
    CGPoint pos;
    if (copy_ax_point(el, kAXPositionAttribute, &pos)) {
        printf("{\"x\":%.0f,\"y\":%.0f}", pos.x, pos.y);
    } else {
        fputs("null", stdout);
    }
    fputs(",\"size\":", stdout);
    CGSize size;
    if (copy_ax_size(el, kAXSizeAttribute, &size)) {
        printf("{\"width\":%.0f,\"height\":%.0f}", size.width, size.height);
    } else {
        fputs("null", stdout);
    }
    fputs(",\"children\":[", stdout);
    if (depth < max_depth && ax_nodes_emitted < AX_MAX_NODES) {
        CFTypeRef children = NULL;
        if (AXUIElementCopyAttributeValue(el, kAXChildrenAttribute, &children) == kAXErrorSuccess &&
            children && CFGetTypeID(children) == CFArrayGetTypeID()) {
            CFArrayRef arr = (CFArrayRef)children;
            CFIndex count = CFArrayGetCount(arr);
            CFIndex emitted = 0;
            for (CFIndex i = 0; i < count; i++) {
                if (ax_nodes_emitted >= AX_MAX_NODES) break;
                CFTypeRef child = CFArrayGetValueAtIndex(arr, i);
                if (!child || CFGetTypeID(child) != AXUIElementGetTypeID()) continue;
                if (emitted > 0) fputs(",", stdout);
                ax_dump_element((AXUIElementRef)child, depth + 1, max_depth);
                emitted++;
            }
        }
        if (children) CFRelease(children);
    }
    fputs("]}", stdout);
}

static int cmd_ax(int max_depth) {
    if (max_depth < 1) max_depth = 1;
    if (max_depth > 8) max_depth = 8;
    AXUIElementRef system = AXUIElementCreateSystemWide();
    if (!system) {
        fprintf(stderr, "bd-macos-input: could not create AX system element\n");
        return 1;
    }
    CFTypeRef app_ref = NULL;
    AXError err = AXUIElementCopyAttributeValue(system, kAXFocusedApplicationAttribute, &app_ref);
    CFRelease(system);
    if (err != kAXErrorSuccess || !app_ref || CFGetTypeID(app_ref) != AXUIElementGetTypeID()) {
        if (app_ref) CFRelease(app_ref);
        fprintf(stderr, "bd-macos-input: could not read frontmost application AX element (error %d)\n", (int)err);
        return 1;
    }
    ax_nodes_emitted = 0;
    ax_dump_element((AXUIElementRef)app_ref, 0, max_depth);
    fputs("\n", stdout);
    CFRelease(app_ref);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        usage();
        return 2;
    }
    const char *cmd = argv[1];
    if (strcmp(cmd, "status") == 0) {
        printf("{\"accessibility\":%s}\n", AXIsProcessTrusted() ? "true" : "false");
        return 0;
    }
    if (!AXIsProcessTrusted()) {
        fprintf(stderr,
                "Accessibility permission required: grant Accessibility to your terminal/app in "
                "System Settings -> Privacy & Security -> Accessibility, then retry\n");
        return 3;
    }
    int n = argc - 2;
    char **args = argv + 2;
    if (strcmp(cmd, "move") == 0) return cmd_move(n, args);
    if (strcmp(cmd, "click") == 0) return cmd_click(n, args);
    if (strcmp(cmd, "drag") == 0) return cmd_drag(n, args);
    if (strcmp(cmd, "scroll") == 0) return cmd_scroll(n, args);
    if (strcmp(cmd, "type") == 0) return cmd_type(n, args);
    if (strcmp(cmd, "key") == 0) return cmd_key(n, args);
    if (strcmp(cmd, "ax") == 0) {
        int depth = 4;
        if (n >= 1) {
            long d = 0;
            if (!parse_long_arg("max_depth", args[0], &d)) return 2;
            if (d < 1) d = 1;
            if (d > 8) d = 8;
            depth = (int)d;
        }
        return cmd_ax(depth);
    }
    fprintf(stderr, "bd-macos-input: unknown command: %s\n", cmd);
    usage();
    return 2;
}
