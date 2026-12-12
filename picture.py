"""
Zooming into an ordinary picture or video: 2D with a depth map, stereo, or a SHARP scene. (3D models and panoramas
have views of their own, see model_view.py and pano.py.)

What is seen is a part of the window as it is without zoom: its middle, in window widths and heights, and how many
times it is enlarged. The depth stays what it was: enlarging a stereo picture would also enlarge the distance between
its two views, up to more than the eyes can follow.
"""

import math
import time

import cv2
import numpy as np

MOST = 32.0  # times
GLIDE = 0.35  # seconds to get to a zone
SEARCH = 0.07  # how far apart the two views of a thing are looked for, in picture widths


class View:
    def __init__(self):
        self.roll = 0.0  # it doesn't lean; the navigation tools ask
        self.base = (0.0, 0.0, 1.0, 1.0)  # where the whole picture is without zoom: x, y, width, height, y down
        self.reset()

    def reset(self, aspect=None):
        self.z, self.x, self.y = 1.0, 0.5, 0.5
        self.gliding = None  # [from, to, how far along]
        self.apart = self.apart_to = 0.0  # how far apart the views of what is in the middle are, in picture widths
        self.measured = (None, 0.0)

    def away(self):
        """Back to the whole picture, with glide()."""
        self.gliding = None
        self.z, self.x, self.y = 1.0, 0.5, 0.5

    def on(self):
        return self.z > 1.0 or self.gliding is not None

    def key(self):
        return self.z, self.x, self.y, self.apart

    # ---- moving -------------------------------------------------------------------------
    def _state(self):
        return self.z, self.x, self.y

    def _keep_in(self):
        """No further than the picture's edge; a side that fits is in the middle."""
        half = 0.5 / self.z
        x0, y0, w, h = self.base
        self.x = min(max(self.x, x0 + half), x0 + w - half) if w > 2 * half else x0 + w / 2
        self.y = min(max(self.y, y0 + half), y0 + h - half) if h > 2 * half else y0 + h / 2

    def zoom_by(self, factor, at=(0.5, 0.5)):
        """What is at this place of the window stays there."""
        self.gliding = None
        z = min(MOST, self.z * factor)
        if z < 1.02:
            self.z, self.x, self.y = 1.0, 0.5, 0.5
            return
        self.x += (at[0] - 0.5) * (1 / self.z - 1 / z)
        self.y += (at[1] - 0.5) * (1 / self.z - 1 / z)
        self.z = z
        self._keep_in()

    def zoom_to(self, x0, y0, x1, y1, aspect=None, opts=None):
        """Fill the window with this part of it."""
        self.gliding = None
        self.x += ((x0 + x1) / 2 - 0.5) / self.z
        self.y += ((y0 + y1) / 2 - 0.5) / self.z
        self.z = min(MOST, self.z / max(abs(x1 - x0), abs(y1 - y0), 1e-3))
        self._keep_in()

    def drag(self, dx, dy):
        self.gliding = None
        self.x -= dx / self.z
        self.y -= dy / self.z
        self._keep_in()

    def glide(self, change):
        """Do change(), but let the view get there smoothly: glide_on() moves it along."""
        a = self._state()
        change()
        b = self._state()
        self.z, self.x, self.y = a
        self.gliding = [a, b, 0.0]

    def glide_on(self, secs):
        """True while it is on its way."""
        if self.gliding is None:
            return False
        a, b, t = self.gliding
        t = min(1.0, t + secs / GLIDE)
        k = t * t * (3.0 - 2.0 * t)
        z = math.exp(math.log(a[0]) + (math.log(b[0]) - math.log(a[0])) * k)
        # the middle moves along with the size of what is seen, so that it goes straight to the zone
        u = (1 / a[0] - 1 / z) / (1 / a[0] - 1 / b[0]) if abs(a[0] / b[0] - 1.0) > 1e-3 else k
        self.z, self.x, self.y = z, a[1] + (b[1] - a[1]) * u, a[2] + (b[2] - a[2]) * u
        self.gliding = [a, b, t]
        if t >= 1.0:
            self.z, self.x, self.y = b
            self.gliding = None
        return True

    # ---- where the picture goes ---------------------------------------------------------
    def place(self, rect, side=0):
        """The place of the picture in the window, from its place without zoom. side: 1 for the left view of a
        stereo picture, -1 for the right one: they move so that what is in the middle keeps its depth."""
        if rect != self.base:
            self.base = rect
            if self.gliding is None and self.z > 1.0:
                self._keep_in()
        x0, y0, w, h = rect
        z = self.z
        return ((x0 - self.x) * z + 0.5 - side * (z - 1.0) * w * self.apart / 2, (y0 - self.y) * z + 0.5, w * z, h * z)

    def seen(self, state=None):
        """The part of the picture in the window, in picture widths and heights: x0, y0, x1, y1."""
        z, x, y = state or self._state()
        bx, by, w, h = self.base
        return tuple(min(1.0, max(0.0, v)) for v in (((x - 0.5 / z) - bx) / w, ((y - 0.5 / z) - by) / h,
                                                      ((x + 0.5 / z) - bx) / w, ((y + 0.5 / z) - by) / h))

    # ---- stereo: the distance between the views -----------------------------------------
    def settle(self, pair, changes, secs):
        """Follow the depth of what is in the middle. pair: the two views, or None. True when it moved."""
        if pair is None or self.z <= 1.0 and self.gliding is None:
            self.apart_to = 0.0 if pair is None else self.apart_to
        else:
            part = self.seen(self.gliding[1] if self.gliding else None)
            key, now = (tuple(round(v, 3) for v in part), id(pair[0])), time.perf_counter()
            old, at = self.measured
            if key != old and (old is None or now - at > (0.4 if changes and key[0] == old[0] else 0.12)):
                self.measured = (key, now)
                d = apart(*pair, part)
                if d is not None:
                    if old is None:
                        self.apart = d
                    self.apart_to = d
        step = self.apart_to - self.apart
        if abs(step) < 2e-5:
            return False
        self.apart += step * min(1.0, secs / 0.15)
        return True

    # ---- copying and recording what is seen ---------------------------------------------
    def cut(self, frame, stereo):
        """(the part of the two views, or of the picture and its depth map, that is in the window, how much to
        multiply the 3D strength with, so that it looks as deep as on the screen)."""
        x0, y0, x1, y1 = self.seen()
        s = (self.z - 1.0) / self.z * self.apart / 2 if stereo else 0.0
        x0, x1 = max(x0, abs(s)), min(x1, 1.0 - abs(s))
        out = []
        for img, dx in zip(frame, (s, -s)):
            h, w = img.shape[:2]
            n, m = max(2, int(round((x1 - x0) * w))), max(2, int(round((y1 - y0) * h)))
            a, b = min(w - n, max(0, int(round((x0 + dx) * w)))), min(h - m, max(0, int(round(y0 * h))))
            out.append(np.ascontiguousarray(img[b:b + m, a:a + n]))
        return tuple(out), 1.0 / max(1e-3, (x1 - x0) * self.z)


def apart(a, b, part):
    """How far apart the two views of what is in the middle of this part are: x in the left view minus x in the right
    one, in picture widths (more is nearer). None when it can't be seen, as in an empty sky."""
    h, w = a.shape[:2]
    if b.shape[:2] != (h, w):
        return None
    x0, y0, x1, y1 = part
    mx, my, hx, hy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * 0.3, (y1 - y0) * 0.3
    ax0, ax1 = int((mx - hx) * w), int((mx + hx) * w)
    ay0, ay1 = int((my - hy) * h), int((my + hy) * h)
    if ax1 - ax0 < 12 or ay1 - ay0 < 8:
        return None
    reach = int(SEARCH * w)
    bx0, bx1 = max(0, ax0 - reach), min(w, ax1 + reach)
    k = min(1.0, 200.0 / (ax1 - ax0))

    def small(img, xa, xb):
        g = cv2.resize(img[ay0:ay1, xa:xb], (max(4, int(round((xb - xa) * k))), max(4, int(round((ay1 - ay0) * min(k, 150.0 / (ay1 - ay0)))))),
                       interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(g, cv2.COLOR_RGB2GRAY)
    t, strip = small(a, ax0, ax1), small(b, bx0, bx1)
    if t.shape[1] > strip.shape[1] or t.std() < 2.0:
        return None
    r = cv2.matchTemplate(strip, t, cv2.TM_CCOEFF_NORMED)[0]
    i = int(r.argmax())
    if r[i] < 0.6:
        return None
    at = float(i)
    if 0 < i < len(r) - 1:  # between the pixels
        l, c, n = float(r[i - 1]), float(r[i]), float(r[i + 1])
        if l + n - 2 * c < -1e-9:
            at += 0.5 * (l - n) / (l + n - 2 * c)
    return (ax0 - (bx0 + at / k)) / w
