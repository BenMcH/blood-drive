// bd-macos-overlay — native macOS AppKit click-through overlay for blood-drive.
//
// Build on macOS (Xcode Command Line Tools):
//   clang -O2 -fobjc-arc -Wall -Wextra -o bd-macos-overlay bd-macos-overlay.m \
//     -framework Cocoa -framework ApplicationServices -framework CoreGraphics -framework Foundation
//
// Takes the same command format as helpers/bd-overlay.c:
//   mark <x> <y> <color> [label]       (coordinates normalized 0..1000)
//   arrow <x1> <y1> <x2> <y2> [color]
//   draw <color> <x1> <y> <x2> <y> ...
//   clear
// Options: --linger-ms N, --file PATH, --cmd LINE (repeatable).

#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>

#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { SHAPE_MARK = 0, SHAPE_ARROW = 1, SHAPE_DRAW = 2 };

typedef struct BDShape {
    int type;
    int color;
    double x, y, x2, y2;
    double pts[128][2];
    int npts;
    char label[160];
} BDShape;

static volatile sig_atomic_t g_stop = 0;
static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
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

@interface BDOverlayView : NSView {
    BDShape *_shapes;
    size_t _shapeCount;
    size_t _shapeCap;
}
- (void)addShape:(const BDShape *)shape;
- (void)clearShapes;
- (void)parseCommandLine:(const char *)line;
- (void)parseCommands:(NSString *)commands;
- (void)parseCommandFile:(NSString *)path;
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

- (void)parseCommandLine:(const char *)line {
    if (!line || !*line) return;
    char *copy = strdup(line);
    if (!copy) return;
    char *save = NULL;
    char *tok = strtok_r(copy, " ", &save);
    if (!tok) {
        free(copy);
        return;
    }
    if (strcmp(tok, "clear") == 0) {
        [self clearShapes];
        free(copy);
        return;
    }
    BDShape s;
    memset(&s, 0, sizeof(s));
    if (strcmp(tok, "mark") == 0) {
        s.type = SHAPE_MARK;
        char *xs = strtok_r(NULL, " ", &save);
        char *ys = strtok_r(NULL, " ", &save);
        char *cs = strtok_r(NULL, " ", &save);
        if (!xs || !ys) {
            free(copy);
            return;
        }
        s.x = atof(xs);
        s.y = atof(ys);
        s.color = parse_color_name(cs);
        char *rest = strtok_r(NULL, "", &save);
        if (rest) {
            while (*rest == ' ') rest++;
            snprintf(s.label, sizeof(s.label), "%s", rest);
        }
    } else if (strcmp(tok, "arrow") == 0) {
        s.type = SHAPE_ARROW;
        char *xs = strtok_r(NULL, " ", &save);
        char *ys = strtok_r(NULL, " ", &save);
        char *x2 = strtok_r(NULL, " ", &save);
        char *y2 = strtok_r(NULL, " ", &save);
        char *cs = strtok_r(NULL, " ", &save);
        if (!xs || !ys || !x2 || !y2) {
            free(copy);
            return;
        }
        s.x = atof(xs);
        s.y = atof(ys);
        s.x2 = atof(x2);
        s.y2 = atof(y2);
        s.color = parse_color_name(cs);
    } else if (strcmp(tok, "draw") == 0) {
        s.type = SHAPE_DRAW;
        char *cs = strtok_r(NULL, " ", &save);
        s.color = parse_color_name(cs);
        char *xs = NULL;
        char *ys = NULL;
        while ((xs = strtok_r(NULL, " ", &save)) && (ys = strtok_r(NULL, " ", &save))) {
            if (s.npts < 128) {
                s.pts[s.npts][0] = atof(xs);
                s.pts[s.npts][1] = atof(ys);
                s.npts++;
            }
        }
        if (s.npts < 2) {
            free(copy);
            return;
        }
    } else {
        free(copy);
        return;
    }
    [self addShape:&s];
    free(copy);
}

- (void)parseCommands:(NSString *)commands {
    if (!commands) return;
    const char *text = [commands UTF8String];
    if (!text) return;
    char *copy = strdup(text);
    if (!copy) return;
    char *save = NULL;
    char *line = strtok_r(copy, "\n", &save);
    while (line) {
        [self parseCommandLine:line];
        line = strtok_r(NULL, "\n", &save);
    }
    free(copy);
}

- (void)parseCommandFile:(NSString *)path {
    if (!path) return;
    NSError *err = nil;
    NSString *text = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&err];
    if (!text) {
        fprintf(stderr, "bd-macos-overlay: could not read %s: %s\n",
                [path UTF8String], err ? [[err localizedDescription] UTF8String] : "unknown error");
        return;
    }
    [self parseCommands:text];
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

int main(int argc, char **argv) {
    @autoreleasepool {
        long linger_ms = 4000;
        NSString *file = nil;
        NSMutableArray<NSString *> *inline_cmds = [NSMutableArray array];
        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--linger-ms") == 0 && i + 1 < argc) {
                linger_ms = atol(argv[++i]);
            } else if (strcmp(argv[i], "--file") == 0 && i + 1 < argc) {
                file = [NSString stringWithUTF8String:argv[++i]];
            } else if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) {
                NSString *cmd = [NSString stringWithUTF8String:argv[++i]];
                if (cmd) [inline_cmds addObject:cmd];
            }
        }
        signal(SIGTERM, handle_signal);
        signal(SIGINT, handle_signal);
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        NSRect frame = NSZeroRect;
        for (NSScreen *screen in [NSScreen screens]) {
            frame = NSUnionRect(frame, screen.frame);
        }
        if (NSIsEmptyRect(frame)) {
            fprintf(stderr, "bd-macos-overlay: no screens available\n");
            return 1;
        }
        BDOverlayView *view = [[BDOverlayView alloc] initWithFrame:NSMakeRect(0.0, 0.0, frame.size.width, frame.size.height)];
        [view setAutoresizingMask:(NSViewWidthSizable | NSViewHeightSizable)];
        for (NSString *cmd in inline_cmds) {
            [view parseCommands:cmd];
        }
        if (file) {
            [view parseCommandFile:file];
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
        NSTimeInterval start = [NSDate timeIntervalSinceReferenceDate];
        while (!g_stop) {
            @autoreleasepool {
                [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                         beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
                [view displayIfNeeded];
            }
            if (linger_ms >= 0) {
                NSTimeInterval elapsed = ([NSDate timeIntervalSinceReferenceDate] - start) * 1000.0;
                if (elapsed >= (double)linger_ms) break;
            }
        }
        [window orderOut:nil];
        [window close];
        return 0;
    }
}
