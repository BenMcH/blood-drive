// bd-macos-overlay — native macOS AppKit click-through overlay daemon for blood-drive.
//
// Build on macOS (Xcode Command Line Tools):
//   clang -O2 -fobjc-arc -Wall -Wextra -o bd-macos-overlay bd-macos-overlay.m \
//     -framework Cocoa -framework ApplicationServices -framework CoreGraphics -framework Foundation
//
// Shared command protocol with helpers/bd-overlay.c (newline-delimited text):
//   mark <x> <y> <color> [ttl=<ms>] [label]
//   arrow <x1> <y1> <x2> <y2> [color] [ttl=<ms>]
//   draw <color> [ttl=<ms>] <x1> <y> <x2> <y> ...
//   text <x> <y> <color> [ttl=<ms>] <body with \n escapes>
//   ttl <ms>
//   clear
//   quit | shutdown
// Coordinates are normalized 0..1000 over the overlay bounds.
// Modes:
//   --daemon --socket PATH [--ttl-ms N] [--idle-seconds N]   persistent daemon
//   --linger-ms N [--file PATH] [--cmd LINE]...              one-shot compatibility

#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

enum { SHAPE_MARK = 0, SHAPE_ARROW = 1, SHAPE_DRAW = 2, SHAPE_TEXT = 3 };
#define BD_LABEL_MAX 1024
#define BD_MAX_CLIENTS 32
#define BD_CLIENT_BUF 8192

typedef struct BDShape {
    int type;
    int color;
    double x, y, x2, y2;
    double pts[128][2];
    int npts;
    char label[BD_LABEL_MAX];
    double expires_at; // absolute CFAbsoluteTime; 0 = never
} BDShape;

typedef struct BDClient {
    int fd;
    char buf[BD_CLIENT_BUF];
    size_t len;
    long long ttl_ms;
} BDClient;

static volatile sig_atomic_t g_stop = 0;
static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static double bd_now(void) {
    return CFAbsoluteTimeGetCurrent();
}

static void color_rgb(int color, double *r, double *g, double *b) {
    switch (color) {
        case 1: *r = 1.0; *g = 0.23; *b = 0.19; break;   // red
        case 2: *r = 0.20; *g = 0.78; *b = 0.35; break;  // green
        case 3: *r = 1.0; *g = 0.62; *b = 0.04; break;   // amber
        case 4: *r = 1.0; *g = 1.0; *b = 1.0; break;     // white
        case 5: *r = 0.0; *g = 0.0; *b = 0.0; break;     // black
        case 0:
        default: *r = 0.18; *g = 0.48; *b = 1.0; break;  // blue
    }
}

static int parse_color_name(const char *s) {
    if (!s) return 0;
    if (strcmp(s, "red") == 0) return 1;
    if (strcmp(s, "green") == 0) return 2;
    if (strcmp(s, "amber") == 0 || strcmp(s, "yellow") == 0 || strcmp(s, "orange") == 0) return 3;
    if (strcmp(s, "white") == 0) return 4;
    if (strcmp(s, "black") == 0) return 5;
    return 0;
}

static char *bd_next_tok(char **p) {
    char *s = *p;
    while (*s == ' ' || *s == '\t') s++;
    if (!*s) {
        *p = s;
        return NULL;
    }
    char *start = s;
    while (*s && *s != ' ' && *s != '\t' && *s != '\r' && *s != '\n') s++;
    if (*s) *s++ = '\0';
    *p = s;
    return start;
}

static char *bd_rest_text(char **p) {
    char *s = *p;
    while (*s == ' ' || *s == '\t') s++;
    size_t len = strlen(s);
    while (len > 0 && (s[len - 1] == '\n' || s[len - 1] == '\r')) s[--len] = '\0';
    *p = s + len;
    return s;
}

static int bd_maybe_take_ttl(char **p, long long *out) {
    char *s = *p;
    while (*s == ' ' || *s == '\t') s++;
    if (strncmp(s, "ttl=", 4) != 0) return 0;
    char *q = s + 4;
    if (*q < '0' || *q > '9') return 0;
    while (*q >= '0' && *q <= '9') q++;
    if (*q && *q != ' ' && *q != '\t' && *q != '\r' && *q != '\n') return 0;
    long long v = strtoll(s + 4, NULL, 10);
    if (v < 0) v = 0;
    *out = v;
    *p = q;
    return 1;
}

static void bd_decode_escapes(const char *src, char *dst, size_t cap) {
    size_t j = 0;
    for (const char *p = src; *p && j + 1 < cap; p++) {
        if (*p == '\\' && p[1]) {
            char c = p[1];
            if (c == 'n') { dst[j++] = '\n'; p++; }
            else if (c == 't') { dst[j++] = '\t'; p++; }
            else if (c == 'r') { dst[j++] = '\r'; p++; }
            else if (c == '\\') { dst[j++] = '\\'; p++; }
            else { dst[j++] = *p; }
        } else {
            dst[j++] = *p;
        }
    }
    dst[j] = '\0';
}

@interface BDOverlayView : NSView {
    BDShape *_shapes;
    size_t _shapeCount;
    size_t _shapeCap;
    long long _defaultTtlMs;
}
- (void)addShape:(const BDShape *)shape;
- (void)clearShapes;
- (void)parseCommandLine:(const char *)line ttl:(long long *)streamTtl;
- (void)parseCommands:(NSString *)commands ttl:(long long *)streamTtl;
- (void)parseCommandFile:(NSString *)path ttl:(long long *)streamTtl;
- (void)pruneExpired;
- (void)setDefaultTtlMs:(long long)ms;
- (void)ensureCapacity:(size_t)need;
@end

@implementation BDOverlayView

- (BOOL)isFlipped {
    return YES;
}

- (BOOL)isOpaque {
    return NO;
}

- (void)dealloc {
    free(_shapes);
}

- (void)setDefaultTtlMs:(long long)ms {
    _defaultTtlMs = ms > 0 ? ms : 0;
}

- (void)ensureCapacity:(size_t)need {
    if (need <= _shapeCap) return;
    size_t cap = _shapeCap > 0 ? _shapeCap : 8;
    while (cap < need) cap *= 2;
    BDShape *next = (BDShape *)realloc(_shapes, cap * sizeof(BDShape));
    if (!next) return;
    _shapes = next;
    _shapeCap = cap;
}

- (void)addShape:(const BDShape *)shape {
    if (!shape) return;
    [self ensureCapacity:_shapeCount + 1];
    if (!_shapes || _shapeCount + 1 > _shapeCap) return;
    _shapes[_shapeCount++] = *shape;
    [self setNeedsDisplay:YES];
}

- (void)clearShapes {
    _shapeCount = 0;
    [self setNeedsDisplay:YES];
}

- (void)pruneExpired {
    double now = bd_now();
    size_t out = 0;
    for (size_t i = 0; i < _shapeCount; i++) {
        if (_shapes[i].expires_at > 0.0 && _shapes[i].expires_at <= now) continue;
        if (out != i) _shapes[out] = _shapes[i];
        out++;
    }
    if (out != _shapeCount) {
        _shapeCount = out;
        [self setNeedsDisplay:YES];
    }
}

- (void)parseCommandLine:(const char *)line ttl:(long long *)streamTtl {
    if (!line || !*line) return;
    char *copy = strdup(line);
    if (!copy) return;
    char *p = copy;
    char *tok = bd_next_tok(&p);
    if (!tok) {
        free(copy);
        return;
    }
    if (strcmp(tok, "clear") == 0) {
        [self clearShapes];
        free(copy);
        return;
    }
    if (strcmp(tok, "ttl") == 0) {
        char *v = bd_next_tok(&p);
        if (v && streamTtl) {
            long long ms = strtoll(v, NULL, 10);
            *streamTtl = ms > 0 ? ms : 0;
        }
        free(copy);
        return;
    }
    if (strcmp(tok, "ping") == 0 || strcmp(tok, "status") == 0) {
        free(copy);
        return;
    }
    BDShape s;
    memset(&s, 0, sizeof(s));
    int ok = 1;
    long long inline_ttl = 0;
    int has_inline = 0;
    if (strcmp(tok, "mark") == 0) {
        s.type = SHAPE_MARK;
        char *xs = bd_next_tok(&p), *ys = bd_next_tok(&p), *cs = bd_next_tok(&p);
        if (!xs || !ys) ok = 0;
        else {
            s.x = atof(xs);
            s.y = atof(ys);
            s.color = parse_color_name(cs);
            has_inline = bd_maybe_take_ttl(&p, &inline_ttl);
            char *rest = bd_rest_text(&p);
            snprintf(s.label, sizeof(s.label), "%s", rest ? rest : "");
        }
    } else if (strcmp(tok, "arrow") == 0) {
        s.type = SHAPE_ARROW;
        char *xs = bd_next_tok(&p), *ys = bd_next_tok(&p);
        char *x2 = bd_next_tok(&p), *y2 = bd_next_tok(&p);
        if (!xs || !ys || !x2 || !y2) ok = 0;
        else {
            s.x = atof(xs);
            s.y = atof(ys);
            s.x2 = atof(x2);
            s.y2 = atof(y2);
            char *save = p;
            while (*save == ' ' || *save == '\t') save++;
            if (strncmp(save, "ttl=", 4) != 0) {
                char *cs = bd_next_tok(&p);
                s.color = parse_color_name(cs);
            }
            has_inline = bd_maybe_take_ttl(&p, &inline_ttl);
        }
    } else if (strcmp(tok, "draw") == 0) {
        s.type = SHAPE_DRAW;
        char *cs = bd_next_tok(&p);
        if (cs && strncmp(cs, "ttl=", 4) == 0) {
            char *end = cs + 4;
            if (*end >= '0' && *end <= '9') {
                inline_ttl = strtoll(end, NULL, 10);
                if (inline_ttl < 0) inline_ttl = 0;
                has_inline = 1;
            }
        } else {
            s.color = parse_color_name(cs);
        }
        has_inline = bd_maybe_take_ttl(&p, &inline_ttl) || has_inline;
        char *xs, *ys;
        while ((xs = bd_next_tok(&p)) && (ys = bd_next_tok(&p))) {
            if (s.npts < 128) {
                s.pts[s.npts][0] = atof(xs);
                s.pts[s.npts][1] = atof(ys);
                s.npts++;
            }
        }
        if (s.npts < 2) ok = 0;
    } else if (strcmp(tok, "text") == 0) {
        s.type = SHAPE_TEXT;
        char *xs = bd_next_tok(&p), *ys = bd_next_tok(&p);
        if (!xs || !ys) ok = 0;
        else {
            s.x = atof(xs);
            s.y = atof(ys);
            s.color = 0;
            char *save = p;
            while (*save == ' ' || *save == '\t') save++;
            if (strncmp(save, "ttl=", 4) != 0) {
                char *cs = bd_next_tok(&p);
                s.color = parse_color_name(cs);
            }
            has_inline = bd_maybe_take_ttl(&p, &inline_ttl);
            char *body = bd_rest_text(&p);
            bd_decode_escapes(body ? body : "", s.label, sizeof(s.label));
            if (!s.label[0]) ok = 0;
        }
    } else {
        ok = 0;
    }
    if (ok) {
        long long ttl = has_inline ? inline_ttl : (streamTtl ? *streamTtl : _defaultTtlMs);
        if (ttl > 0) s.expires_at = bd_now() + (double)ttl / 1000.0;
        [self addShape:&s];
    }
    free(copy);
}

- (void)parseCommands:(NSString *)commands ttl:(long long *)streamTtl {
    if (!commands) return;
    const char *text = [commands UTF8String];
    if (!text) return;
    char *copy = strdup(text);
    if (!copy) return;
    char *save = NULL;
    char *line = strtok_r(copy, "\n", &save);
    while (line) {
        [self parseCommandLine:line ttl:streamTtl];
        line = strtok_r(NULL, "\n", &save);
    }
    free(copy);
}

- (void)parseCommandFile:(NSString *)path ttl:(long long *)streamTtl {
    if (!path) return;
    NSError *err = nil;
    NSString *text = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&err];
    if (!text) {
        fprintf(stderr, "bd-macos-overlay: could not read %s: %s\n",
                [path UTF8String], err ? [[err localizedDescription] UTF8String] : "unknown error");
        return;
    }
    [self parseCommands:text ttl:streamTtl];
}

- (void)drawRect:(NSRect)dirtyRect {
    [[NSColor clearColor] setFill];
    NSRectFill(dirtyRect);
    NSRect b = [self bounds];
    double w = b.size.width > 1.0 ? (double)b.size.width - 1.0 : 1.0;
    double h = b.size.height > 1.0 ? (double)b.size.height - 1.0 : 1.0;
    [NSGraphicsContext saveGraphicsState];
    for (size_t i = 0; i < _shapeCount; i++) {
        const BDShape *s = &_shapes[i];
        double r = 0.18, g = 0.48, bl = 1.0;
        color_rgb(s->color, &r, &g, &bl);
        NSColor *color = [NSColor colorWithCalibratedRed:r green:g blue:bl alpha:0.95];
        if (s->type == SHAPE_TEXT) {
            NSString *body = [NSString stringWithUTF8String:s->label];
            if (!body) continue;
            NSArray<NSString *> *lines = [body componentsSeparatedByString:@"\n"];
            NSDictionary *attrs = @{
                NSFontAttributeName: [NSFont boldSystemFontOfSize:20.0],
                NSForegroundColorAttributeName: [NSColor colorWithCalibratedRed:r green:g blue:bl alpha:1.0]
            };
            double maxw = 0.0;
            for (NSString *line in lines) {
                NSSize te = [line sizeWithAttributes:attrs];
                if (te.width > maxw) maxw = te.width;
            }
            double lineh = 24.0;
            double pad = 10.0;
            double boxw = maxw + pad * 2.0;
            double boxh = (double)[lines count] * lineh + pad * 2.0 - 4.0;
            double bx = s->x / 1000.0 * w;
            double by = s->y / 1000.0 * h;
            if (bx + boxw > w - 4.0) bx = w - boxw - 4.0;
            if (bx < 4.0) bx = 4.0;
            if (by + boxh > h - 4.0) by = h - boxh - 4.0;
            if (by < 4.0) by = 4.0;
            [[NSColor colorWithCalibratedRed:0.05 green:0.07 blue:0.10 alpha:0.86] setFill];
            NSRectFill(NSMakeRect(bx, by, boxw, boxh));
            [[NSColor colorWithCalibratedRed:r green:g blue:bl alpha:0.95] setStroke];
            NSBezierPath *border = [NSBezierPath bezierPathWithRect:NSMakeRect(bx + 1.0, by + 1.0, boxw - 2.0, boxh - 2.0)];
            [border setLineWidth:2.0];
            [border stroke];
            for (NSUInteger j = 0; j < [lines count]; j++) {
                NSString *line = [lines objectAtIndex:j];
                [line drawAtPoint:NSMakePoint(bx + pad, by + pad + (double)j * lineh) withAttributes:attrs];
            }
            continue;
        }
        [color setStroke];
        if (s->type == SHAPE_MARK) {
            double px = s->x / 1000.0 * w;
            double py = s->y / 1000.0 * h;
            double radius = 28.0;
            if (s->label[0]) radius = fmax(28.0, (double)strlen(s->label) * 7.0 + 18.0);
            NSString *label = s->label[0] ? [NSString stringWithUTF8String:s->label] : nil;
            if (label && [label rangeOfString:@"box"].location != NSNotFound) {
                NSRect box = NSMakeRect(px - radius, py - radius * 0.6, radius * 2.0, radius * 1.2);
                NSBezierPath *path = [NSBezierPath bezierPathWithRect:box];
                [path setLineWidth:5.0];
                [path stroke];
            } else {
                NSRect oval = NSMakeRect(px - radius, py - radius, radius * 2.0, radius * 2.0);
                NSBezierPath *path = [NSBezierPath bezierPathWithOvalInRect:oval];
                [path setLineWidth:5.0];
                [path stroke];
            }
            if (label) {
                NSDictionary *attrs = @{
                    NSFontAttributeName: [NSFont boldSystemFontOfSize:18.0],
                    NSForegroundColorAttributeName: [NSColor whiteColor]
                };
                NSSize te = [label sizeWithAttributes:attrs];
                double tx = px + radius + 10.0;
                if (tx + te.width + 12.0 > w) tx = px - radius - te.width - 22.0;
                double ty = py - 8.0;
                NSRect bg = NSMakeRect(tx - 6.0, ty - te.height - 4.0, te.width + 12.0, te.height + 12.0);
                [[NSColor colorWithCalibratedRed:0.05 green:0.07 blue:0.10 alpha:0.82] setFill];
                NSRectFill(bg);
                [label drawAtPoint:NSMakePoint(tx, bg.origin.y + 4.0) withAttributes:attrs];
            }
        } else if (s->type == SHAPE_ARROW) {
            double x1 = s->x / 1000.0 * w;
            double y1 = s->y / 1000.0 * h;
            double x2 = s->x2 / 1000.0 * w;
            double y2 = s->y2 / 1000.0 * h;
            NSBezierPath *path = [NSBezierPath bezierPath];
            [path setLineWidth:5.0];
            [path moveToPoint:NSMakePoint(x1, y1)];
            [path lineToPoint:NSMakePoint(x2, y2)];
            double ang = atan2(y2 - y1, x2 - x1);
            double hl = 18.0;
            [path moveToPoint:NSMakePoint(x2, y2)];
            [path lineToPoint:NSMakePoint(x2 - hl * cos(ang - 0.45), y2 - hl * sin(ang - 0.45))];
            [path moveToPoint:NSMakePoint(x2, y2)];
            [path lineToPoint:NSMakePoint(x2 - hl * cos(ang + 0.45), y2 - hl * sin(ang + 0.45))];
            [path stroke];
        } else if (s->type == SHAPE_DRAW) {
            NSBezierPath *path = [NSBezierPath bezierPath];
            [path setLineWidth:5.0];
            for (int j = 0; j < s->npts; j++) {
                double px = s->pts[j][0] / 1000.0 * w;
                double py = s->pts[j][1] / 1000.0 * h;
                if (j == 0) [path moveToPoint:NSMakePoint(px, py)];
                else [path lineToPoint:NSMakePoint(px, py)];
            }
            [path stroke];
        }
    }
    [NSGraphicsContext restoreGraphicsState];
}

@end

@interface BDPanel : NSWindow
@end

@implementation BDPanel
- (BOOL)canBecomeKeyWindow {
    return NO;
}
- (BOOL)canBecomeMainWindow {
    return NO;
}
@end

static int bd_ensure_parent_dir(const char *path) {
    char dir[512];
    snprintf(dir, sizeof(dir), "%s", path);
    char *slash = strrchr(dir, '/');
    if (!slash || slash == dir) return 0;
    *slash = '\0';
    struct stat st;
    if (stat(dir, &st) == 0) {
        if (!S_ISDIR(st.st_mode)) return -1;
        const char *base = strrchr(dir, '/');
        base = base ? base + 1 : dir;
        if (strncmp(base, "blood-drive-", 12) == 0 && st.st_uid == geteuid()) chmod(dir, 0700);
        return 0;
    }
    if (mkdir(dir, 0700) != 0 && errno != EEXIST) return -1;
    chmod(dir, 0700);
    return 0;
}

// Returns: >=0 listener fd, -2 if another daemon owns the socket,
// -1 on error.
static int bd_setup_socket(const char *path) {
    if (!path || !*path) return -1;
    if (strlen(path) >= sizeof(((struct sockaddr_un *)0)->sun_path)) {
        fprintf(stderr, "bd-macos-overlay: socket path is too long\n");
        return -1;
    }
    if (bd_ensure_parent_dir(path) != 0) {
        fprintf(stderr, "bd-macos-overlay: cannot create socket directory\n");
        return -1;
    }
    struct stat st;
    if (lstat(path, &st) == 0) {
        int probe = socket(AF_UNIX, SOCK_STREAM, 0);
        if (probe >= 0) {
            struct sockaddr_un addr;
            memset(&addr, 0, sizeof(addr));
            addr.sun_family = AF_UNIX;
            snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
            int rc = connect(probe, (struct sockaddr *)&addr, sizeof(addr));
            close(probe);
            if (rc == 0) return -2;
        }
        unlink(path);
    }
    umask(0077);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        fprintf(stderr, "bd-macos-overlay: bind %s failed: %s\n", path, strerror(errno));
        close(fd);
        return -1;
    }
    chmod(path, 0600);
    if (listen(fd, 16) != 0) {
        close(fd);
        unlink(path);
        return -1;
    }
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    return fd;
}

static void bd_close_client(BDClient *clients, int *count, int idx) {
    if (idx < 0 || idx >= *count) return;
    close(clients[idx].fd);
    if (idx != *count - 1) clients[idx] = clients[*count - 1];
    (*count)--;
}

static int bd_process_client_lines(BDClient *c, BDOverlayView *view, int *quit_flag) {
    int changed = 0;
    while (c->len > 0) {
        char *nl = memchr(c->buf, '\n', c->len);
        if (!nl) break;
        size_t offset = (size_t)(nl - c->buf);
        *nl = '\0';
        char *line = c->buf;
        if (strcmp(line, "quit") == 0 || strcmp(line, "shutdown") == 0) {
            *quit_flag = 1;
            c->len = 0;
            return 1;
        }
        long long ttl = c->ttl_ms;
        [view parseCommandLine:line ttl:&ttl];
        c->ttl_ms = ttl;
        size_t consumed = offset + 1;
        memmove(c->buf, c->buf + consumed, c->len - consumed);
        c->len -= consumed;
        changed = 1;
    }
    return changed;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        long linger_ms = 4000;
        long long ttl_ms = 0;
        long long idle_seconds = 900;
        int daemon_mode = 0;
        NSString *file = nil;
        const char *socket_path = NULL;
        NSMutableArray<NSString *> *inline_cmds = [NSMutableArray array];
        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--linger-ms") == 0 && i + 1 < argc) {
                linger_ms = atol(argv[++i]);
            } else if (strcmp(argv[i], "--ttl-ms") == 0 && i + 1 < argc) {
                ttl_ms = atoll(argv[++i]);
                if (ttl_ms < 0) ttl_ms = 0;
            } else if (strcmp(argv[i], "--idle-seconds") == 0 && i + 1 < argc) {
                idle_seconds = atoll(argv[++i]);
                if (idle_seconds < 0) idle_seconds = 0;
            } else if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc) {
                socket_path = argv[++i];
                daemon_mode = 1;
            } else if (strcmp(argv[i], "--daemon") == 0) {
                daemon_mode = 1;
            } else if (strcmp(argv[i], "--file") == 0 && i + 1 < argc) {
                file = [NSString stringWithUTF8String:argv[++i]];
            } else if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) {
                NSString *cmd = [NSString stringWithUTF8String:argv[++i]];
                if (cmd) [inline_cmds addObject:cmd];
            }
        }
        if (daemon_mode && !socket_path) {
            static char fallback[512];
            const char *tmp = getenv("TMPDIR");
            if (!tmp || !*tmp) tmp = "/tmp";
            const char *user = getenv("USER");
            if (!user || !*user) user = "user";
            snprintf(fallback, sizeof(fallback), "%s/blood-drive-%s/overlay.sock", tmp, user);
            socket_path = fallback;
        }
        int listen_fd = -1;
        if (daemon_mode) {
            listen_fd = bd_setup_socket(socket_path);
            if (listen_fd == -2) return 0;
            if (listen_fd < 0) return 1;
        }
        signal(SIGTERM, handle_signal);
        signal(SIGINT, handle_signal);
        signal(SIGPIPE, SIG_IGN);
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        NSRect frame = NSZeroRect;
        for (NSScreen *screen in [NSScreen screens]) {
            frame = NSUnionRect(frame, screen.frame);
        }
        if (NSIsEmptyRect(frame)) {
            fprintf(stderr, "bd-macos-overlay: no screens available\n");
            if (listen_fd >= 0) {
                close(listen_fd);
                unlink(socket_path);
            }
            return 1;
        }
        BDOverlayView *view = [[BDOverlayView alloc] initWithFrame:NSMakeRect(0.0, 0.0, frame.size.width, frame.size.height)];
        [view setDefaultTtlMs:ttl_ms];
        [view setAutoresizingMask:(NSViewWidthSizable | NSViewHeightSizable)];
        long long stream_ttl = ttl_ms;
        if (!daemon_mode) {
            for (NSString *cmd in inline_cmds) {
                [view parseCommands:cmd ttl:&stream_ttl];
            }
            if (file) {
                [view parseCommandFile:file ttl:&stream_ttl];
            }
        }
        BDPanel *window = [[BDPanel alloc] initWithContentRect:frame
                                                     styleMask:NSWindowStyleMaskBorderless
                                                       backing:NSBackingStoreBuffered
                                                         defer:NO];
        [window setOpaque:NO];
        [window setBackgroundColor:[NSColor clearColor]];
        [window setHasShadow:NO];
        [window setIgnoresMouseEvents:YES];
        [window setReleasedWhenClosed:NO];
        [window setLevel:NSScreenSaverWindowLevel];
        [window setCollectionBehavior:(NSWindowCollectionBehaviorCanJoinAllSpaces |
                                       NSWindowCollectionBehaviorStationary |
                                       NSWindowCollectionBehaviorFullScreenAuxiliary |
                                       NSWindowCollectionBehaviorIgnoresCycle)];
        [window setContentView:view];
        [window setFrame:frame display:NO];
        [NSApp finishLaunching];
        [window orderFrontRegardless];
        [view setNeedsDisplay:YES];
        [window displayIfNeeded];
        if (daemon_mode) {
            BDClient clients[BD_MAX_CLIENTS];
            memset(clients, 0, sizeof(clients));
            int client_count = 0;
            int quit_flag = 0;
            double last_activity = bd_now();
            while (!g_stop && !quit_flag) {
                // Accept new socket clients.
                for (;;) {
                    int cfd = accept(listen_fd, NULL, NULL);
                    if (cfd < 0) break;
                    int flags = fcntl(cfd, F_GETFL, 0);
                    if (flags >= 0) fcntl(cfd, F_SETFL, flags | O_NONBLOCK);
                    if (client_count >= BD_MAX_CLIENTS) {
                        close(cfd);
                        continue;
                    }
                    memset(&clients[client_count], 0, sizeof(BDClient));
                    clients[client_count].fd = cfd;
                    clients[client_count].ttl_ms = ttl_ms;
                    client_count++;
                    last_activity = bd_now();
                }
                int dirty = 0;
                for (int i = client_count - 1; i >= 0; i--) {
                    int drop = 0;
                    for (;;) {
                        if (clients[i].len >= sizeof(clients[i].buf)) {
                            drop = 1;
                            break;
                        }
                        ssize_t n = read(clients[i].fd, clients[i].buf + clients[i].len, sizeof(clients[i].buf) - clients[i].len);
                        if (n > 0) {
                            clients[i].len += (size_t)n;
                            dirty |= bd_process_client_lines(&clients[i], view, &quit_flag);
                            last_activity = bd_now();
                            if (quit_flag) break;
                        } else if (n == 0) {
                            if (clients[i].len > 0) {
                                clients[i].buf[clients[i].len] = '\0';
                                long long ttl = clients[i].ttl_ms;
                                [view parseCommandLine:clients[i].buf ttl:&ttl];
                                clients[i].len = 0;
                                dirty = 1;
                            }
                            drop = 1;
                            break;
                        } else {
                            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                            drop = 1;
                            break;
                        }
                    }
                    if (drop) bd_close_client(clients, &client_count, i);
                }
                [view pruneExpired];
                if (dirty) {
                    [view setNeedsDisplay:YES];
                    [view displayIfNeeded];
                }
                if (quit_flag) break;
                if (idle_seconds > 0 && bd_now() - last_activity >= (double)idle_seconds) break;
                @autoreleasepool {
                    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
                    [view displayIfNeeded];
                }
            }
            for (int i = client_count - 1; i >= 0; i--) {
                close(clients[i].fd);
            }
            close(listen_fd);
            unlink(socket_path);
        } else {
            NSTimeInterval start = [NSDate timeIntervalSinceReferenceDate];
            while (!g_stop) {
                @autoreleasepool {
                    [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                             beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
                    [view pruneExpired];
                    [view displayIfNeeded];
                }
                if (linger_ms >= 0) {
                    NSTimeInterval elapsed = ([NSDate timeIntervalSinceReferenceDate] - start) * 1000.0;
                    if (elapsed >= (double)linger_ms) break;
                }
            }
        }
        [window orderOut:nil];
        [window close];
        return 0;
    }
}
