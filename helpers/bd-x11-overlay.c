#define _GNU_SOURCE
#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xrender.h>
#include <X11/extensions/shape.h>
#include <cairo/cairo.h>
#include <cairo/cairo-xlib.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

/* bd-x11-overlay — persistent click-through X11 overlay daemon for blood-drive.
 *
 * Speaks the same newline-delimited command protocol over the same kind of
 * Unix socket as helpers/bd-overlay.c (Wayland layer-shell). One override-
 * redirect window is created per X screen. Pointer events pass through via an
 * empty XShape input region. With a compositor and a 32-bit ARGB visual the
 * window is genuinely transparent; without one it falls back to a shaped
 * window whose bounding region is derived from the rendered annotation alpha,
 * so only the drawn marks/arrows/text are visible.
 *
 * Build: sh helpers/build-x11-overlay.sh
 */

/* Shapes and colors ------------------------------------------------------ */

enum { SHAPE_MARK = 0, SHAPE_ARROW = 1, SHAPE_DRAW = 2, SHAPE_TEXT = 3 };
#define LABEL_MAX 1024
#define MAX_CLIENTS 32
#define CLIENT_BUF 8192

typedef struct Shape {
  int type;
  int color;
  double x, y, x2, y2;
  double pts[128][2];
  int npts;
  char label[LABEL_MAX];
  long long expires_ms; /* 0 = never */
  struct Shape *next;
} Shape;

static Shape *shapes = NULL;
static long long default_ttl_ms = 0;
static int dirty_flag = 0;
static int quit_flag = 0;
static volatile sig_atomic_t g_stop = 0;
static long long last_activity_ms = 0;
static long long idle_seconds = 900;

static long long now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (long long)ts.tv_sec * 1000LL + (long long)(ts.tv_nsec / 1000000L);
}

static void on_signal(int sig) {
  (void)sig;
  g_stop = 1;
}

static void free_shapes(void) {
  Shape *s = shapes;
  while (s) {
    Shape *n = s->next;
    free(s);
    s = n;
  }
  shapes = NULL;
}

static void add_shape(Shape *s) {
  s->next = shapes;
  shapes = s;
  dirty_flag = 1;
}

static int parse_color(const char *s) {
  if (!s) return 0;
  if (strcmp(s, "red") == 0) return 1;
  if (strcmp(s, "green") == 0) return 2;
  if (strcmp(s, "amber") == 0 || strcmp(s, "yellow") == 0 || strcmp(s, "orange") == 0) return 3;
  if (strcmp(s, "white") == 0) return 4;
  if (strcmp(s, "black") == 0) return 5;
  return 0;
}

static void color_rgb(int color, double *r, double *g, double *b) {
  switch (color) {
    case 1: *r = 1.0; *g = 0.23; *b = 0.19; break;      /* red */
    case 2: *r = 0.20; *g = 0.78; *b = 0.35; break;      /* green */
    case 3: *r = 1.0; *g = 0.62; *b = 0.04; break;       /* amber */
    case 4: *r = 1.0; *g = 1.0; *b = 1.0; break;         /* white */
    case 5: *r = 0.0; *g = 0.0; *b = 0.0; break;         /* black */
    default: *r = 0.18; *g = 0.48; *b = 1.0; break;      /* blue */
  }
}

/* Command parsing -------------------------------------------------------- */

static char *next_tok(char **p) {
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

static char *rest_text(char **p) {
  char *s = *p;
  while (*s == ' ' || *s == '\t') s++;
  size_t len = strlen(s);
  while (len > 0 && (s[len - 1] == '\n' || s[len - 1] == '\r')) s[--len] = '\0';
  *p = s + len;
  return s;
}

static int maybe_take_ttl(char **p, long long *out) {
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

static void decode_escapes(const char *src, char *dst, size_t cap) {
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

static long long shape_expiry(long long inline_ttl, int has_inline, long long stream_ttl) {
  long long ttl = has_inline ? inline_ttl : stream_ttl;
  if (ttl > 0) return now_ms() + ttl;
  return 0;
}

static void parse_command(char *line, long long *stream_ttl) {
  if (!line) return;
  char *p = line;
  char *tok = next_tok(&p);
  if (!tok) return;
  if (strcmp(tok, "clear") == 0) {
    free_shapes();
    dirty_flag = 1;
    return;
  }
  if (strcmp(tok, "ttl") == 0) {
    char *v = next_tok(&p);
    if (v) {
      long long ms = strtoll(v, NULL, 10);
      if (ms < 0) ms = 0;
      *stream_ttl = ms;
    }
    return;
  }
  if (strcmp(tok, "quit") == 0 || strcmp(tok, "shutdown") == 0) {
    quit_flag = 1;
    return;
  }
  if (strcmp(tok, "ping") == 0 || strcmp(tok, "status") == 0) return;

  Shape *s = calloc(1, sizeof(Shape));
  if (!s) return;
  int known = 1;
  if (strcmp(tok, "mark") == 0) {
    s->type = SHAPE_MARK;
    char *xs = next_tok(&p), *ys = next_tok(&p);
    if (!xs || !ys) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    char *cs = next_tok(&p);
    s->color = parse_color(cs);
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    char *rest = rest_text(&p);
    decode_escapes(rest ? rest : "", s->label, sizeof(s->label));
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "arrow") == 0) {
    s->type = SHAPE_ARROW;
    char *xs = next_tok(&p), *ys = next_tok(&p), *x2 = next_tok(&p), *y2 = next_tok(&p);
    if (!xs || !ys || !x2 || !y2) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    s->x2 = atof(x2);
    s->y2 = atof(y2);
    s->color = 0;
    char *save = p;
    while (*save == ' ' || *save == '\t') save++;
    if (strncmp(save, "ttl=", 4) != 0) {
      char *cs = next_tok(&p);
      if (cs) s->color = parse_color(cs);
    }
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "draw") == 0) {
    s->type = SHAPE_DRAW;
    char *cs = next_tok(&p);
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    if (cs && strncmp(cs, "ttl=", 4) == 0) {
      s->color = 0;
      char *end = cs + 4;
      if (*end >= '0' && *end <= '9') {
        ttl = strtoll(end, NULL, 10);
        if (ttl < 0) ttl = 0;
        has_ttl = 1;
      }
    } else {
      s->color = parse_color(cs);
    }
    char *xs, *ys;
    while ((xs = next_tok(&p)) && (ys = next_tok(&p))) {
      if (s->npts < 128) {
        s->pts[s->npts][0] = atof(xs);
        s->pts[s->npts][1] = atof(ys);
        s->npts++;
      }
    }
    if (s->npts < 2) { free(s); return; }
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "text") == 0) {
    s->type = SHAPE_TEXT;
    char *xs = next_tok(&p), *ys = next_tok(&p);
    if (!xs || !ys) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    s->color = 0;
    char *save = p;
    while (*save == ' ' || *save == '\t') save++;
    if (strncmp(save, "ttl=", 4) != 0) {
      char *cs = next_tok(&p);
      if (cs) s->color = parse_color(cs);
    }
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    char *body = rest_text(&p);
    decode_escapes(body ? body : "", s->label, sizeof(s->label));
    if (!s->label[0]) { free(s); return; }
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else {
    known = 0;
  }
  if (!known) { free(s); return; }
  add_shape(s);
}

static void parse_file(const char *path) {
  FILE *f = fopen(path, "r");
  if (!f) return;
  char buf[4096];
  long long ttl = default_ttl_ms;
  while (fgets(buf, sizeof(buf), f)) parse_command(buf, &ttl);
  fclose(f);
}

static int prune_expired(long long now) {
  int removed = 0;
  Shape **pp = &shapes;
  while (*pp) {
    Shape *s = *pp;
    if (s->expires_ms > 0 && s->expires_ms <= now) {
      *pp = s->next;
      free(s);
      removed = 1;
    } else {
      pp = &s->next;
    }
  }
  if (removed) dirty_flag = 1;
  return removed;
}

static long long next_expiry_ms(void) {
  long long best = 0;
  for (Shape *s = shapes; s; s = s->next) {
    if (s->expires_ms > 0 && (best == 0 || s->expires_ms < best)) best = s->expires_ms;
  }
  return best;
}

/* X11 outputs ----------------------------------------------------------- */

typedef struct X11Output {
  int screen;
  Window root;
  Window win;
  Visual *visual;
  Colormap colormap;
  int depth;
  int width, height;
  int use_argb;
  int xrender_ok;
  struct X11Output *next;
} X11Output;

static Display *dpy = NULL;
static X11Output *outputs = NULL;
static int x_connection_lost = 0;
static int xerror_ignored = 0;

typedef enum {
  OVERLAY_MODE_AUTO = 0,
  OVERLAY_MODE_ARGB = 1,
  OVERLAY_MODE_SHAPE = 2,
} OverlayMode;

static OverlayMode overlay_mode = OVERLAY_MODE_AUTO;

static int on_x_error(Display *d, XErrorEvent *ev) {
  (void)d;
  if (ev && (ev->error_code == BadWindow || ev->error_code == BadMatch || ev->error_code == BadDrawable)) {
    xerror_ignored = 1;
    return 0;
  }
  xerror_ignored = 1;
  return 0;
}

static int on_x_io_error(Display *d) {
  (void)d;
  x_connection_lost = 1;
  return 0;
}

static int screen_has_compositor(Display *d, int screen) {
  char name[64];
  snprintf(name, sizeof(name), "_NET_WM_CM_S%d", screen);
  Atom a = XInternAtom(d, name, False);
  if (a == None) return 0;
  return XGetSelectionOwner(d, a) != None;
}

static Visual *find_argb_visual(Display *d, int screen) {
  XVisualInfo templ;
  memset(&templ, 0, sizeof(templ));
  templ.screen = screen;
  templ.depth = 32;
  templ.class = TrueColor;
  int n = 0;
  XVisualInfo *infos = XGetVisualInfo(d, VisualScreenMask | VisualDepthMask | VisualClassMask, &templ, &n);
  if (!infos) return NULL;
  Visual *best = NULL;
  for (int i = 0; i < n; i++) {
    XRenderPictFormat *fmt = XRenderFindVisualFormat(d, infos[i].visual);
    if (fmt && fmt->type == PictTypeDirect && fmt->direct.alphaMask != 0) {
      best = infos[i].visual;
      break;
    }
  }
  XFree(infos);
  return best;
}

static double sx(double norm, int width) {
  return norm / 1000.0 * (double)(width > 1 ? width - 1 : 1);
}

static double sy(double norm, int height) {
  return norm / 1000.0 * (double)(height > 1 ? height - 1 : 1);
}

static void draw_text_shape(cairo_t *cr, const Shape *s, int width, int height) {
  double r, g, b;
  color_rgb(s->color, &r, &g, &b);
  double px = sx(s->x, width);
  double py = sy(s->y, height);
  char *copy = strdup(s->label);
  if (!copy) return;
  char *lines[32];
  int nlines = 0;
  char *p = copy;
  while (p && nlines < 32) {
    lines[nlines++] = p;
    char *nl = strchr(p, '\n');
    if (nl) {
      *nl = '\0';
      p = nl + 1;
    } else {
      p = NULL;
    }
  }
  cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
  cairo_set_font_size(cr, 20.0);
  double maxw = 0.0;
  for (int i = 0; i < nlines; i++) {
    cairo_text_extents_t te;
    cairo_text_extents(cr, lines[i], &te);
    if (te.x_advance > maxw) maxw = te.x_advance;
  }
  double lineh = 24.0;
  double pad = 10.0;
  double boxw = maxw + pad * 2.0;
  double boxh = (double)nlines * lineh + pad * 2.0 - 4.0;
  double bx = px;
  double by = py;
  if (bx + boxw > (double)width - 4.0) bx = (double)width - boxw - 4.0;
  if (bx < 4.0) bx = 4.0;
  if (by + boxh > (double)height - 4.0) by = (double)height - boxh - 4.0;
  if (by < 4.0) by = 4.0;
  cairo_set_source_rgba(cr, 0.05, 0.07, 0.10, 0.86);
  cairo_rectangle(cr, bx, by, boxw, boxh);
  cairo_fill(cr);
  cairo_set_source_rgba(cr, r, g, b, 0.95);
  cairo_set_line_width(cr, 2.0);
  cairo_rectangle(cr, bx + 1.0, by + 1.0, boxw - 2.0, boxh - 2.0);
  cairo_stroke(cr);
  cairo_set_source_rgba(cr, r, g, b, 1.0);
  for (int i = 0; i < nlines; i++) {
    cairo_move_to(cr, bx + pad, by + pad + 18.0 + (double)i * lineh);
    cairo_show_text(cr, lines[i]);
  }
  free(copy);
}

static void draw_shapes(cairo_t *cr, int width, int height) {
  for (Shape *s = shapes; s; s = s->next) {
    if (s->type == SHAPE_TEXT) {
      draw_text_shape(cr, s, width, height);
      continue;
    }
    double r, g, b;
    color_rgb(s->color, &r, &g, &b);
    cairo_set_source_rgba(cr, r, g, b, 0.95);
    cairo_set_line_width(cr, 5.0);
    if (s->type == SHAPE_MARK) {
      double px = sx(s->x, width), py = sy(s->y, height);
      double radius = 28.0;
      if (s->label[0]) radius = fmax(28.0, (double)strlen(s->label) * 7.0 + 18.0);
      if (s->label[0] && strstr(s->label, "box")) {
        cairo_rectangle(cr, px - radius, py - radius * 0.6, radius * 2.0, radius * 1.2);
        cairo_stroke(cr);
      } else {
        cairo_arc(cr, px, py, radius, 0, 2.0 * M_PI);
        cairo_stroke(cr);
      }
      if (s->label[0]) {
        cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
        cairo_set_font_size(cr, 18.0);
        cairo_text_extents_t te;
        cairo_text_extents(cr, s->label, &te);
        double tx = px + radius + 10.0;
        if (tx + te.width + 12.0 > (double)width) tx = px - radius - te.width - 22.0;
        if (tx < 4.0) tx = 4.0;
        double ty = py - 8.0;
        cairo_set_source_rgba(cr, 0.05, 0.07, 0.10, 0.82);
        cairo_rectangle(cr, tx - 6.0, ty - te.height - 4.0, te.width + 12.0, te.height + 12.0);
        cairo_fill(cr);
        cairo_set_source_rgba(cr, 1, 1, 1, 1);
        cairo_move_to(cr, tx, ty);
        cairo_show_text(cr, s->label);
      }
    } else if (s->type == SHAPE_ARROW) {
      double x1 = sx(s->x, width), y1 = sy(s->y, height);
      double x2 = sx(s->x2, width), y2 = sy(s->y2, height);
      cairo_move_to(cr, x1, y1);
      cairo_line_to(cr, x2, y2);
      cairo_stroke(cr);
      double ang = atan2(y2 - y1, x2 - x1);
      double hl = 18.0;
      cairo_move_to(cr, x2, y2);
      cairo_line_to(cr, x2 - hl * cos(ang - 0.45), y2 - hl * sin(ang - 0.45));
      cairo_move_to(cr, x2, y2);
      cairo_line_to(cr, x2 - hl * cos(ang + 0.45), y2 - hl * sin(ang + 0.45));
      cairo_stroke(cr);
    } else if (s->type == SHAPE_DRAW) {
      for (int i = 0; i < s->npts; i++) {
        double px = sx(s->pts[i][0], width), py = sy(s->pts[i][1], height);
        if (i == 0) cairo_move_to(cr, px, py);
        else cairo_line_to(cr, px, py);
      }
      cairo_stroke(cr);
    }
  }
}

static void set_empty_input_shape(Window win) {
  XShapeCombineRectangles(dpy, win, ShapeInput, 0, 0, NULL, 0, ShapeSet, Unsorted);
}

static void set_full_bounding_shape(Window win, int width, int height) {
  XRectangle rect;
  if (width > 65535) width = 65535;
  if (height > 65535) height = 65535;
  rect.x = 0;
  rect.y = 0;
  rect.width = (unsigned short)width;
  rect.height = (unsigned short)height;
  XShapeCombineRectangles(dpy, win, ShapeBounding, 0, 0, &rect, 1, ShapeSet, Unsorted);
}

static void set_empty_bounding_shape(Window win) {
  XShapeCombineRectangles(dpy, win, ShapeBounding, 0, 0, NULL, 0, ShapeSet, Unsorted);
}

/* Build a depth-1 X bitmap from Cairo ARGB32 alpha and apply it as the
 * bounding shape. Without a compositor this is what makes the overlay
 * visually transparent except where annotations are drawn. */
static void apply_alpha_bounding_shape(X11Output *o, cairo_surface_t *cs) {
  int w = o->width, h = o->height;
  if (w <= 0 || h <= 0) return;
  cairo_surface_flush(cs);
  const unsigned char *data = cairo_image_surface_get_data(cs);
  int stride = cairo_image_surface_get_stride(cs);
  if (!data) return;
  int bit_order = XBitmapBitOrder(dpy);
  int pad_bits = XBitmapPad(dpy);
  if (pad_bits <= 0) pad_bits = 8;
  int mstride = ((w + pad_bits - 1) / pad_bits) * (pad_bits / 8);
  if (mstride <= 0) return;
  unsigned char *bits = calloc((size_t)h, (size_t)mstride);
  if (!bits) return;
  for (int y = 0; y < h; y++) {
    const uint32_t *row = (const uint32_t *)(const void *)(data + (size_t)y * (size_t)stride);
    unsigned char *mrow = bits + (size_t)y * (size_t)mstride;
    for (int x = 0; x < w; x++) {
      uint32_t pix = row[x];
      unsigned int alpha = (unsigned int)(pix >> 24);
      if (alpha <= 8u) continue;
      if (bit_order == LSBFirst) {
        mrow[x >> 3] |= (unsigned char)(1u << (x & 7));
      } else {
        mrow[x >> 3] |= (unsigned char)(0x80u >> (x & 7));
      }
    }
  }
  Pixmap mask = XCreateBitmapFromData(dpy, o->win, (const char *)bits, (unsigned)w, (unsigned)h);
  free(bits);
  if (mask != None) {
    XShapeCombineMask(dpy, o->win, ShapeBounding, 0, 0, mask, ShapeSet);
    XFreePixmap(dpy, mask);
  } else {
    set_empty_bounding_shape(o->win);
  }
}

static int output_sync_size(X11Output *o) {
  if (!dpy || x_connection_lost) return 0;
  Window root_ret;
  int x = 0, y = 0;
  unsigned int w = 0, h = 0, bw = 0, depth = 0;
  if (!XGetGeometry(dpy, o->root, &root_ret, &x, &y, &w, &h, &bw, &depth)) return -1;
  if ((int)w != o->width || (int)h != o->height) {
    o->width = (int)w;
    o->height = (int)h;
    XMoveResizeWindow(dpy, o->win, 0, 0, w, h);
    return 1;
  }
  return 0;
}

static void render_output(X11Output *o) {
  if (!o || !dpy || x_connection_lost) return;
  output_sync_size(o);
  if (o->width <= 0 || o->height <= 0) return;

  if (o->use_argb) {
    cairo_surface_t *cs = cairo_xlib_surface_create(dpy, o->win, o->visual, o->width, o->height);
    if (cairo_surface_status(cs) != CAIRO_STATUS_SUCCESS) {
      cairo_surface_destroy(cs);
      o->use_argb = 0;
      render_output(o);
      return;
    }
    cairo_t *cr = cairo_create(cs);
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    cairo_set_source_rgba(cr, 0, 0, 0, 0);
    cairo_paint(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
    draw_shapes(cr, o->width, o->height);
    cairo_destroy(cr);
    cairo_surface_flush(cs);
    cairo_surface_destroy(cs);
    set_full_bounding_shape(o->win, o->width, o->height);
  } else {
    /* Offscreen alpha render drives the bounding shape mask. */
    cairo_surface_t *mask_surf = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, o->width, o->height);
    if (cairo_surface_status(mask_surf) == CAIRO_STATUS_SUCCESS) {
      cairo_t *mcr = cairo_create(mask_surf);
      cairo_set_operator(mcr, CAIRO_OPERATOR_SOURCE);
      cairo_set_source_rgba(mcr, 0, 0, 0, 0);
      cairo_paint(mcr);
      cairo_set_operator(mcr, CAIRO_OPERATOR_OVER);
      draw_shapes(mcr, o->width, o->height);
      cairo_destroy(mcr);
      apply_alpha_bounding_shape(o, mask_surf);
    }
    cairo_surface_destroy(mask_surf);

    /* Draw the visible contents onto the opaque X11 window. The bounding
     * shape clips it to the annotation pixels. */
    cairo_surface_t *cs = cairo_xlib_surface_create(dpy, o->win, o->visual, o->width, o->height);
    if (cairo_surface_status(cs) == CAIRO_STATUS_SUCCESS) {
      cairo_t *cr = cairo_create(cs);
      cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
      cairo_set_source_rgba(cr, 0, 0, 0, 1);
      cairo_paint(cr);
      cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
      draw_shapes(cr, o->width, o->height);
      cairo_destroy(cr);
      cairo_surface_flush(cs);
    }
    cairo_surface_destroy(cs);
  }
  set_empty_input_shape(o->win);
  XRaiseWindow(dpy, o->win);
}

static void render_all(void) {
  for (X11Output *o = outputs; o; o = o->next) render_output(o);
  if (dpy && !x_connection_lost) XFlush(dpy);
}

static void set_window_properties(Window win) {
  XStoreName(dpy, win, "blood-drive-overlay");
  Atom net_wm_name = XInternAtom(dpy, "_NET_WM_NAME", False);
  Atom utf8 = XInternAtom(dpy, "UTF8_STRING", False);
  const char *name = "blood-drive-overlay";
  XChangeProperty(dpy, win, net_wm_name, utf8, 8, PropModeReplace, (const unsigned char *)name, (int)strlen(name));
  Atom wt = XInternAtom(dpy, "_NET_WM_WINDOW_TYPE", False);
  Atom overlay_atom = XInternAtom(dpy, "_NET_WM_WINDOW_TYPE_OVERLAY", False);
  unsigned long type_val = (unsigned long)overlay_atom;
  XChangeProperty(dpy, win, wt, XA_ATOM, 32, PropModeReplace, (unsigned char *)&type_val, 1);
  Atom bypass = XInternAtom(dpy, "_NET_WM_BYPASS_COMPOSITOR", False);
  unsigned long one = 1;
  XChangeProperty(dpy, win, bypass, XA_CARDINAL, 32, PropModeReplace, (unsigned char *)&one, 1);
  Atom pid_atom = XInternAtom(dpy, "_NET_WM_PID", False);
  unsigned long pid_val = (unsigned long)getpid();
  XChangeProperty(dpy, win, pid_atom, XA_CARDINAL, 32, PropModeReplace, (unsigned char *)&pid_val, 1);
}

static X11Output *output_create(int screen) {
  X11Output *o = calloc(1, sizeof(X11Output));
  if (!o) return NULL;
  o->screen = screen;
  o->root = RootWindow(dpy, screen);
  o->width = DisplayWidth(dpy, screen);
  o->height = DisplayHeight(dpy, screen);
  if (o->width <= 0 || o->height <= 0) {
    free(o);
    return NULL;
  }
  Visual *argb = NULL;
  int argb_depth = 32;
  int have_compositor = screen_has_compositor(dpy, screen);
  int want_argb = 0;
  if (overlay_mode == OVERLAY_MODE_ARGB) {
    want_argb = 1;
  } else if (overlay_mode == OVERLAY_MODE_AUTO && have_compositor) {
    want_argb = 1;
  }
  if (want_argb) {
    argb = find_argb_visual(dpy, screen);
    if (argb) {
      o->visual = argb;
      o->depth = argb_depth;
      o->use_argb = 1;
    } else if (overlay_mode == OVERLAY_MODE_ARGB) {
      fprintf(stderr, "bd-x11-overlay: requested ARGB visual unavailable; falling back to shaped window\n");
    }
  }
  if (!o->visual) {
    o->visual = DefaultVisual(dpy, screen);
    o->depth = DefaultDepth(dpy, screen);
    o->use_argb = 0;
  }
  o->colormap = XCreateColormap(dpy, o->root, o->visual, AllocNone);
  XSetWindowAttributes attrs;
  memset(&attrs, 0, sizeof(attrs));
  attrs.override_redirect = True;
  attrs.border_pixel = 0;
  attrs.background_pixmap = None;
  attrs.colormap = o->colormap;
  attrs.event_mask = ExposureMask | StructureNotifyMask;
  o->win = XCreateWindow(dpy, o->root, 0, 0, (unsigned)o->width, (unsigned)o->height, 0, o->depth,
                         InputOutput, o->visual,
                         CWOverrideRedirect | CWBorderPixel | CWBackPixmap | CWColormap | CWEventMask,
                         &attrs);
  if (!o->win) {
    XFreeColormap(dpy, o->colormap);
    free(o);
    return NULL;
  }
  set_window_properties(o->win);
  set_empty_input_shape(o->win);
  if (o->use_argb) set_full_bounding_shape(o->win, o->width, o->height);
  else set_empty_bounding_shape(o->win);
  XSelectInput(dpy, o->root, StructureNotifyMask);
  XMapRaised(dpy, o->win);
  return o;
}

static int x11_connect(void) {
  dpy = XOpenDisplay(NULL);
  if (!dpy) {
    fprintf(stderr, "bd-x11-overlay: cannot open X11 display (DISPLAY is unset or unreachable)\n");
    return -1;
  }
  int ev = 0, err = 0;
  if (!XShapeQueryExtension(dpy, &ev, &err)) {
    fprintf(stderr, "bd-x11-overlay: X server lacks the SHAPE extension\n");
    XCloseDisplay(dpy);
    dpy = NULL;
    return -1;
  }
  if (!XRenderQueryExtension(dpy, &ev, &err)) {
    fprintf(stderr, "bd-x11-overlay: X server lacks the RENDER extension\n");
    XCloseDisplay(dpy);
    dpy = NULL;
    return -1;
  }
  XSetErrorHandler(on_x_error);
  XSetIOErrorHandler(on_x_io_error);
  int n = ScreenCount(dpy);
  for (int i = 0; i < n; i++) {
    X11Output *o = output_create(i);
    if (!o) continue;
    o->next = outputs;
    outputs = o;
  }
  if (!outputs) {
    fprintf(stderr, "bd-x11-overlay: could not create an overlay window\n");
    XCloseDisplay(dpy);
    dpy = NULL;
    return -1;
  }
  XSync(dpy, False);
  return 0;
}

static void x11_cleanup(void) {
  X11Output *o = outputs;
  while (o) {
    X11Output *n = o->next;
    if (dpy && !x_connection_lost) {
      if (o->win) XDestroyWindow(dpy, o->win);
      if (o->colormap) XFreeColormap(dpy, o->colormap);
    }
    free(o);
    o = n;
  }
  outputs = NULL;
  if (dpy) {
    if (!x_connection_lost) XSync(dpy, False);
    XCloseDisplay(dpy);
    dpy = NULL;
  }
}

static int x11_process_events(void) {
  int dirty = 0;
  if (!dpy || x_connection_lost) return 0;
  while (XPending(dpy) > 0) {
    XEvent ev;
    XNextEvent(dpy, &ev);
    if (ev.type == Expose || ev.type == ConfigureNotify || ev.type == MapNotify) {
      dirty = 1;
    } else if (ev.type == DestroyNotify) {
      x_connection_lost = 1;
    }
  }
  return dirty;
}

/* Control socket --------------------------------------------------------- */

typedef struct Client {
  int fd;
  char buf[CLIENT_BUF];
  size_t len;
  long long ttl_ms;
} Client;

static int client_count = 0;

static int ensure_parent_dir(const char *path) {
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

static int setup_socket(const char *path) {
  if (!path || !*path) return -1;
  if (strlen(path) >= sizeof(((struct sockaddr_un *)0)->sun_path)) {
    fprintf(stderr, "bd-x11-overlay: socket path is too long\n");
    return -1;
  }
  if (ensure_parent_dir(path) != 0) {
    fprintf(stderr, "bd-x11-overlay: cannot create socket directory\n");
    return -1;
  }
  struct stat st;
  if (lstat(path, &st) == 0) {
    int probe = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (probe >= 0) {
      struct sockaddr_un addr;
      memset(&addr, 0, sizeof(addr));
      addr.sun_family = AF_UNIX;
      snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
      int rc = connect(probe, (struct sockaddr *)&addr, sizeof(addr));
      close(probe);
      if (rc == 0) {
        /* Another daemon already owns this socket. */
        return 1;
      }
    }
    unlink(path);
  }
  umask(0077);
  int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
  if (fd < 0) return -1;
  struct sockaddr_un addr;
  memset(&addr, 0, sizeof(addr));
  addr.sun_family = AF_UNIX;
  snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
  if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
    fprintf(stderr, "bd-x11-overlay: bind %s failed: %s\n", path, strerror(errno));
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

static void close_client(Client *clients, int idx) {
  if (idx < 0 || idx >= client_count) return;
  close(clients[idx].fd);
  if (idx != client_count - 1) clients[idx] = clients[client_count - 1];
  client_count--;
}

static void process_client_data(Client *c, int *dirty) {
  while (c->len > 0) {
    char *nl = memchr(c->buf, '\n', c->len);
    if (!nl) break;
    size_t offset = (size_t)(nl - c->buf);
    *nl = '\0';
    long long ttl = c->ttl_ms;
    parse_command(c->buf, &ttl);
    c->ttl_ms = ttl;
    size_t consumed = offset + 1;
    memmove(c->buf, c->buf + consumed, c->len - consumed);
    c->len -= consumed;
    *dirty = 1;
    last_activity_ms = now_ms();
    if (quit_flag) break;
  }
}

static int daemon_loop(const char *socket_path) {
  int lfd = setup_socket(socket_path);
  if (lfd == 1) {
    /* Another daemon already serves this socket. */
    return 0;
  }
  if (lfd < 0) return 1;
  if (x11_connect() != 0) {
    close(lfd);
    unlink(socket_path);
    return 1;
  }
  Client clients[MAX_CLIENTS];
  memset(clients, 0, sizeof(clients));
  last_activity_ms = now_ms();
  dirty_flag = 1;
  while (!g_stop && !quit_flag && !x_connection_lost) {
    if (x11_process_events()) dirty_flag = 1;
    long long now = now_ms();
    prune_expired(now);
    if (dirty_flag) {
      render_all();
      dirty_flag = 0;
    }
    long long timeout = 200;
    long long exp = next_expiry_ms();
    if (exp > 0) {
      long long d = exp - now;
      if (d < 0) d = 0;
      if (d < timeout) timeout = d;
    }
    if (idle_seconds > 0) {
      long long remain = last_activity_ms + idle_seconds * 1000LL - now;
      if (remain < 0) remain = 0;
      if (remain < timeout) timeout = remain;
    }
    struct pollfd pfds[2 + MAX_CLIENTS];
    int nfds = 0;
    int x_idx = nfds;
    pfds[nfds].fd = ConnectionNumber(dpy);
    pfds[nfds].events = POLLIN;
    pfds[nfds].revents = 0;
    nfds++;
    int listen_idx = nfds;
    pfds[nfds].fd = lfd;
    pfds[nfds].events = POLLIN;
    pfds[nfds].revents = 0;
    nfds++;
    for (int i = 0; i < client_count; i++) {
      pfds[nfds].fd = clients[i].fd;
      pfds[nfds].events = POLLIN;
      pfds[nfds].revents = 0;
      nfds++;
    }
    int pr = poll(pfds, (nfds_t)nfds, (int)timeout);
    if (pr < 0) {
      if (errno == EINTR) continue;
      break;
    }
    if (pfds[x_idx].revents & (POLLIN | POLLERR | POLLHUP)) {
      if (x11_process_events()) dirty_flag = 1;
      if (pfds[x_idx].revents & (POLLERR | POLLHUP)) {
        x_connection_lost = 1;
        break;
      }
      if (x_connection_lost) break;
    }
    if (pfds[listen_idx].revents & POLLIN) {
      for (;;) {
        int cfd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (cfd < 0) break;
        if (client_count >= MAX_CLIENTS) {
          close(cfd);
          continue;
        }
        memset(&clients[client_count], 0, sizeof(Client));
        clients[client_count].fd = cfd;
        clients[client_count].ttl_ms = default_ttl_ms;
        client_count++;
      }
    }
    /* Nonblocking read pass over every open client (including newly
       accepted ones). */
    int extra_dirty = 0;
    for (int i = client_count - 1; i >= 0; i--) {
      if (i >= client_count) continue;
      int fd = clients[i].fd;
      int drop = 0;
      for (;;) {
        if (clients[i].len >= sizeof(clients[i].buf)) {
          drop = 1;
          break;
        }
        ssize_t n = read(fd, clients[i].buf + clients[i].len, sizeof(clients[i].buf) - clients[i].len);
        if (n > 0) {
          clients[i].len += (size_t)n;
          process_client_data(&clients[i], &extra_dirty);
          if (quit_flag) break;
        } else if (n == 0) {
          if (clients[i].len > 0) {
            clients[i].buf[clients[i].len] = '\0';
            long long ttl = clients[i].ttl_ms;
            parse_command(clients[i].buf, &ttl);
            clients[i].len = 0;
            extra_dirty = 1;
          }
          drop = 1;
          break;
        } else {
          if (errno == EAGAIN || errno == EWOULDBLOCK) break;
          drop = 1;
          break;
        }
      }
      if (drop) close_client(clients, i);
    }
    if (extra_dirty) dirty_flag = 1;
    if (quit_flag) break;
    if (idle_seconds > 0 && now_ms() - last_activity_ms >= idle_seconds * 1000LL) break;
  }
  for (int i = client_count - 1; i >= 0; i--) close_client(clients, i);
  close(lfd);
  unlink(socket_path);
  x11_cleanup();
  return 0;
}

/* Program entry ---------------------------------------------------------- */

static const char *default_socket_path(void) {
  static char fallback[512];
  const char *env_sock = getenv("BLOOD_DRIVE_OVERLAY_SOCKET");
  if (env_sock && *env_sock) return env_sock;
  const char *runtime = getenv("XDG_RUNTIME_DIR");
  if (runtime && *runtime) {
    snprintf(fallback, sizeof(fallback), "%s/blood-drive-overlay.sock", runtime);
  } else {
    const char *tmp = getenv("TMPDIR");
    if (!tmp || !*tmp) tmp = "/tmp";
    const char *user = getenv("USER");
    if (!user || !*user) user = "user";
    snprintf(fallback, sizeof(fallback), "%s/blood-drive-%s/overlay.sock", tmp, user);
  }
  return fallback;
}

int main(int argc, char **argv) {
  long long linger_ms = 4000;
  const char *file = NULL;
  const char *socket_path = NULL;
  char *cmds[64];
  int ncmds = 0;
  int daemon_mode = 0;
  int i;
  for (i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--linger-ms") == 0 && i + 1 < argc) {
      linger_ms = atol(argv[++i]);
    } else if (strcmp(argv[i], "--ttl-ms") == 0 && i + 1 < argc) {
      default_ttl_ms = atoll(argv[++i]);
      if (default_ttl_ms < 0) default_ttl_ms = 0;
    } else if (strcmp(argv[i], "--idle-seconds") == 0 && i + 1 < argc) {
      idle_seconds = atoll(argv[++i]);
      if (idle_seconds < 0) idle_seconds = 0;
    } else if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc) {
      socket_path = argv[++i];
      daemon_mode = 1;
    } else if (strcmp(argv[i], "--daemon") == 0) {
      daemon_mode = 1;
    } else if (strcmp(argv[i], "--file") == 0 && i + 1 < argc) {
      file = argv[++i];
    } else if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) {
      if (ncmds < 64) cmds[ncmds++] = argv[++i];
    } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
      printf("usage: bd-x11-overlay [--daemon] [--socket PATH] [--ttl-ms N] [--idle-seconds N]\n"
             "       bd-x11-overlay [--cmd LINE]... [--file PATH] [--linger-ms N]\n"
             "env: DISPLAY, BLOOD_DRIVE_OVERLAY_SOCKET, BLOOD_DRIVE_X11_OVERLAY_MODE=auto|argb|shape\n");
      return 0;
    }
  }
  const char *mode_env = getenv("BLOOD_DRIVE_X11_OVERLAY_MODE");
  if (mode_env) {
    if (strcmp(mode_env, "shape") == 0) overlay_mode = OVERLAY_MODE_SHAPE;
    else if (strcmp(mode_env, "argb") == 0) overlay_mode = OVERLAY_MODE_ARGB;
    else overlay_mode = OVERLAY_MODE_AUTO;
  }
  signal(SIGPIPE, SIG_IGN);
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);

  if (daemon_mode) {
    if (!socket_path || !*socket_path) socket_path = default_socket_path();
    int rc = daemon_loop(socket_path);
    free_shapes();
    return rc;
  }

  /* One-shot compatibility mode: load commands, show one window, linger. */
  for (int ci = 0; ci < ncmds; ci++) {
    char *copy = strdup(cmds[ci]);
    if (copy) {
      long long ttl = default_ttl_ms;
      parse_command(copy, &ttl);
      free(copy);
    }
  }
  if (file) parse_file(file);
  if (x11_connect() != 0) {
    free_shapes();
    return 1;
  }
  dirty_flag = 1;
  long long start = now_ms();
  while (!x_connection_lost && !g_stop && !quit_flag) {
    if (x11_process_events()) dirty_flag = 1;
    long long now = now_ms();
    prune_expired(now);
    if (dirty_flag) {
      render_all();
      dirty_flag = 0;
    }
    if (linger_ms >= 0 && now - start >= linger_ms) break;
    int timeout = 200;
    long long exp = next_expiry_ms();
    if (exp > 0) {
      long long d = exp - now;
      if (d < 0) d = 0;
      if (d < timeout) timeout = d;
    }
    struct pollfd pfd;
    pfd.fd = ConnectionNumber(dpy);
    pfd.events = POLLIN;
    pfd.revents = 0;
    int pr = poll(&pfd, 1, timeout);
    if (pr > 0 && (pfd.revents & (POLLIN | POLLERR | POLLHUP))) {
      if (x11_process_events()) dirty_flag = 1;
      if (pfd.revents & (POLLERR | POLLHUP)) x_connection_lost = 1;
    }
  }
  free_shapes();
  x11_cleanup();
  return 0;
}
