"""
Drawing Gaussian splats (model3d.Splats) that can be turned and walked through, with OpenGL.

Splats are see-through, so they must be drawn far to near, and that order changes as the view turns.
A worker thread picks the splats in view and sorts them by their distance to the screen's plane; the
last order is drawn until the next is ready. Both eyes look at right angles to the screen, through it
like a window, so one order is right for both of them, and for every place your head may be.

Colours that change with the direction (spherical harmonics) are worked out on the graphics card, once
per splat and change of view, into a texture that both eyes' drawing reads.
"""

import threading

import numpy as np

GL = None  # PyOpenGL, loaded with the renderer

ROW = 2048  # the colours' texture is this wide
CUT = 1.3  # splats further in front of the screen than this times the comfortable limit aren't drawn

VERT = """
#version 330
uniform samplerBuffer tA;   // x y z cxx
uniform samplerBuffer tB;   // cxy cxz cyy cyz
uniform samplerBuffer tC;   // czz
uniform usamplerBuffer tOrder;
uniform sampler2D tColor;
uniform mat3 rot;
uniform float scale;
uniform vec3 pivot;
uniform vec3 eye;
uniform float shift;
uniform vec2 focal;         // pixels per unit of x/distance and y/distance
uniform vec2 center;        // where the eye's straight-ahead ray lands, in pixels
uniform vec2 vp;
uniform float nearest;      // nearer splats aren't drawn; they fade out on the way
uniform vec2 lean;          // the steepest rays on the screen, as x/distance and y/distance
out vec4 col;
out vec2 off;
flat out vec3 conic;
flat out float inv;         // 1 / distance

void main() {
    int i = int(texelFetch(tOrder, gl_InstanceID).r);
    gl_Position = vec4(0.0, 0.0, 2.0, 1.0);  // culled unless it is drawn below
    col = vec4(0.0); off = vec2(0.0); conic = vec3(0.0); inv = 0.0;
    vec4 a = texelFetch(tA, i);
    vec3 d = rot * (a.xyz - pivot) * scale + vec3(0.0, 0.0, shift) - eye;
    float z = -d.z;
    if (z < nearest)
        return;
    inv = 1.0 / z;
    vec4 b = texelFetch(tB, i);
    mat3 S = mat3(a.w, b.x, b.y, b.x, b.z, b.w, b.y, b.w, texelFetch(tC, i).r);
    vec2 p = focal * d.xy * inv + center;
    // EWA splatting: the Gaussian's footprint on the screen, through the projection's Jacobian. The
    // direction is kept to what the screen shows: further out the approximation grows without end
    vec2 q = clamp(d.xy * inv, -lean, lean);
    mat3 M = transpose(rot) * scale;
    vec3 j0 = M * vec3(focal.x * inv, 0.0, focal.x * q.x * inv);
    vec3 j1 = M * vec3(0.0, focal.y * inv, focal.y * q.y * inv);
    float cxx = dot(j0, S * j0) + 0.3;
    float cxy = dot(j0, S * j1);
    float cyy = dot(j1, S * j1) + 0.3;
    float det = cxx * cyy - cxy * cxy;
    if (!(det > 0.0))
        return;
    col = texelFetch(tColor, ivec2(i % ROW, i / ROW), 0);
    col.a *= smoothstep(nearest, nearest * 1.4, z);
    // Quad along the ellipse's axes, out to where the splat fades below 1/255
    float k = min(sqrt(2.0 * log(max(255.0 * col.a, 1.0001))), 3.0);
    float mid = 0.5 * (cxx + cyy);
    float disc = sqrt(max(mid * mid - det, 0.0));
    float l1 = mid + disc, l2 = max(mid - disc, 0.0);
    vec2 v1 = abs(cxy) > 1e-6 ? normalize(vec2(cxy, l1 - cxx)) : (cxx >= cyy ? vec2(1, 0) : vec2(0, 1));
    vec2 v2 = vec2(-v1.y, v1.x);
    float lim = max(vp.x, vp.y);
    float r1 = min(k * sqrt(l1), lim), r2 = min(k * sqrt(l2), lim);
    if (r1 < 0.3)
        return;
    if (p.x + r1 < 0.0 || p.x - r1 > vp.x || p.y + r1 < 0.0 || p.y - r1 > vp.y)
        return;
    conic = vec3(cyy, -cxy, cxx) / det;
    vec2 c = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0 - 1.0;
    off = c.x * r1 * v1 + c.y * r2 * v2;
    gl_Position = vec4((p + off) / vp * 2.0 - 1.0, 0.0, 1.0);
}
""".replace("ROW", str(ROW))

FRAG = """
#version 330
in vec4 col;
in vec2 off;
flat in vec3 conic;
flat in float inv;
uniform bool wantDepth;
out vec4 frag;

void main() {
    float power = -0.5 * (conic.x * off.x * off.x + conic.z * off.y * off.y) - conic.y * off.x * off.y;
    float alpha = min(0.99, col.a * exp(min(power, 0.0)));
    if (alpha < 1.0 / 255.0)
        discard;
    frag = vec4((wantDepth ? vec3(inv) : col.rgb) * alpha, alpha);  // premultiplied, drawn far to near
}
"""

# One pixel per splat: its colour from the direction it is seen from
COLOR_VERT = """
#version 330
void main() {
    gl_Position = vec4(vec2((gl_VertexID << 1) & 2, gl_VertexID & 2) * 2.0 - 1.0, 0.0, 1.0);
}
"""
COLOR_FRAG = """
#version 330
uniform samplerBuffer tA;
uniform samplerBuffer tSH;   // 3 * terms numbers per splat, four to a texel
uniform samplerBuffer tAlpha;
uniform vec3 from;           // where it is seen from, in the model's units
uniform int terms;
uniform int count;
out vec4 frag;
void main() {
    int i = int(gl_FragCoord.y) * ROW + int(gl_FragCoord.x);
    if (i >= count)
        discard;
    vec3 d = normalize(texelFetch(tA, i).xyz - from);
    float x = d.x, y = d.y, z = d.z, xx = x * x, yy = y * y, zz = z * z;
    float Y[16];
    Y[0] = 0.28209479;
    Y[1] = -0.48860251 * y;
    Y[2] = 0.48860251 * z;
    Y[3] = -0.48860251 * x;
    Y[4] = 1.09254843 * x * y;
    Y[5] = -1.09254843 * y * z;
    Y[6] = 0.31539157 * (2.0 * zz - xx - yy);
    Y[7] = -1.09254843 * x * z;
    Y[8] = 0.54627422 * (xx - yy);
    Y[9] = -0.59004359 * y * (3.0 * xx - yy);
    Y[10] = 2.89061144 * x * y * z;
    Y[11] = -0.45704580 * y * (4.0 * zz - xx - yy);
    Y[12] = 0.37317633 * z * (2.0 * zz - 3.0 * xx - 3.0 * yy);
    Y[13] = -0.45704580 * x * (4.0 * zz - xx - yy);
    Y[14] = 1.44530572 * z * (xx - yy);
    Y[15] = -0.59004359 * x * (xx - 3.0 * yy);
    int per = (3 * terms + 3) / 4;
    vec4 t[12];
    for (int k = 0; k < per; k++)
        t[k] = texelFetch(tSH, i * per + k);
    vec3 c = vec3(0.5);
    for (int k = 0; k < terms; k++) {
        int at = 3 * k;
        c += Y[k] * vec3(t[at / 4][at % 4], t[(at + 1) / 4][(at + 1) % 4], t[(at + 2) / 4][(at + 2) % 4]);
    }
    frag = vec4(clamp(c, 0.0, 1.0), texelFetch(tAlpha, i).r);
}
""".replace("ROW", str(ROW))


def order(splats, f):
    """The splats in view of f (model_view.Frame), far to near, as uint32 numbers."""
    m = (f.rot * f.scale).astype(np.float32)
    at = (f.rot @ f.pivot * f.scale).astype(np.float32)
    z = f.dist - f.shift + at[2] - splats.pos @ m[2]  # the distance from the usual place of the eyes
    ok = z > f.nearest * 0.7
    reach = splats.size * np.float32(3.0 * f.scale)
    for row, half, a in ((m[0], f.hw, at[0]), (m[1], f.hh, at[1])):
        # a margin for moving your head, and for turning while the next order is being made
        ok &= np.abs(splats.pos @ row - a) < z * np.float32(1.35 * half / f.dist) + reach + np.float32(0.15 * half)
    idx = np.flatnonzero(ok)
    if not len(idx):
        return np.zeros(0, np.uint32)
    z = np.log(z[idx])
    lo, hi = float(z.min()), float(z.max())
    key = ((hi - z) * np.float32(65535.0 / max(hi - lo, 1e-6))).clip(0, 65535).astype(np.uint16)
    return idx[np.argsort(key, kind="stable")].astype(np.uint32)  # a radix sort: 20 ms for 2 million


class Sorter:
    """Makes orders on its own thread, always for the newest view asked for."""

    def __init__(self):
        self.cond = threading.Condition()
        self.want = self.done = None  # (splats, frame) asked for; (id, frame, order) made
        threading.Thread(target=self._run, daemon=True).start()

    def ask(self, splats, frame):
        with self.cond:
            self.want = (splats, frame)
            self.cond.notify()

    def take(self):
        with self.cond:
            done, self.done = self.done, None
            return done

    def clear(self):
        with self.cond:
            self.want = self.done = None

    def _run(self):
        while True:
            with self.cond:
                while self.want is None:
                    self.cond.wait()
                splats, frame = self.want
                self.want = None
            try:
                made = order(splats, frame)
            except Exception as e:  # such as no memory: the last order stays
                print("[LeiaSR] sorting the splats failed: %s" % e, flush=True)
                continue
            with self.cond:
                self.done = (id(splats), frame, made)
            del splats, frame, made


class SplatRenderer:
    def __init__(self):
        global GL
        from OpenGL import GL
        from leiasr_core import compile_program
        self.prog = compile_program(VERT, FRAG)
        self.loc = {n: GL.glGetUniformLocation(self.prog, n) for n in (
            "tA", "tB", "tC", "tOrder", "tColor", "rot", "scale", "pivot", "eye", "shift", "focal", "center", "vp",
            "nearest", "lean", "wantDepth")}
        self.color = compile_program(COLOR_VERT, COLOR_FRAG)
        self.cloc = {n: GL.glGetUniformLocation(self.color, n) for n in ("tA", "tSH", "tAlpha", "from", "terms", "count")}
        self.vao = GL.glGenVertexArrays(1)
        self.sorter = Sorter()
        self.splats = None  # the ones on the graphics card
        self.bufs, self.texs, self.fbo = {}, {}, None
        self.ordered = None  # the Frame the order was made for
        self.colored = self.asked = None  # the keys of the Frames the colours were made, and an order asked, for
        self.orders = 0  # how many were used so far
        self.count = 0

    # ---- on the graphics card -------------------------------------------------------------
    def _buffer(self, name, a, fmt):
        if name not in self.bufs:
            self.bufs[name], self.texs[name] = GL.glGenBuffers(1), GL.glGenTextures(1)
        GL.glBindBuffer(GL.GL_TEXTURE_BUFFER, self.bufs[name])
        GL.glBufferData(GL.GL_TEXTURE_BUFFER, max(a.nbytes, 4), a if a.nbytes else None,
                        GL.GL_STREAM_DRAW if name == "order" else GL.GL_STATIC_DRAW)
        GL.glBindTexture(GL.GL_TEXTURE_BUFFER, self.texs[name])
        GL.glTexBuffer(GL.GL_TEXTURE_BUFFER, fmt, self.bufs[name])
        GL.glBindTexture(GL.GL_TEXTURE_BUFFER, 0)
        GL.glBindBuffer(GL.GL_TEXTURE_BUFFER, 0)

    def upload(self, s):
        if self.splats is s:
            return
        self.release()
        self.splats = s
        n, limit = len(s), int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_BUFFER_SIZE))
        rows = (n + ROW - 1) // ROW
        if n > limit or rows > int(GL.glGetIntegerv(GL.GL_MAX_TEXTURE_SIZE)):
            raise MemoryError("it has more splats than this graphics card can draw")
        while GL.glGetError():
            pass
        self._buffer("a", np.ascontiguousarray(np.concatenate([s.pos, s.cov[:, :1]], 1), np.float32), GL.GL_RGBA32F)
        self._buffer("b", np.ascontiguousarray(s.cov[:, 1:5], np.float32), GL.GL_RGBA32F)
        self._buffer("c", np.ascontiguousarray(s.cov[:, 5], np.float32), GL.GL_R32F)
        self.terms = s.sh.shape[1] // 3
        per = (3 * self.terms + 3) // 4
        while self.terms > 1 and n * per > limit:  # too big with every term: leave out the finest ones
            self.terms = {16: 9, 9: 4, 4: 1}[self.terms]
            per = (3 * self.terms + 3) // 4
        img = np.zeros((rows * ROW, 4), np.uint8)
        if self.terms > 1:
            sh = np.zeros((n, 4 * per), np.float16)
            sh[:, :3 * self.terms] = s.sh[:, :3 * self.terms]
            self._buffer("sh", sh.reshape(-1, 4), GL.GL_RGBA16F)
            self._buffer("alpha", s.alpha, GL.GL_R8)
        else:
            img[:n, :3] = (np.clip(0.5 + 0.28209479 * s.sh[:, :3].astype(np.float32), 0, 1) * 255 + 0.5).astype(np.uint8)
            img[:n, 3] = s.alpha
        tex = self.texs["color"] = GL.glGenTextures(1)
        GL.glBindTexture(GL.GL_TEXTURE_2D, tex)
        GL.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        GL.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, ROW, rows, 0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, img)
        for k in (GL.GL_TEXTURE_MIN_FILTER, GL.GL_TEXTURE_MAG_FILTER):
            GL.glTexParameteri(GL.GL_TEXTURE_2D, k, GL.GL_NEAREST)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        self.rows = rows
        if self.terms > 1:
            self.fbo = GL.glGenFramebuffers(1)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.fbo)
            GL.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0, GL.GL_TEXTURE_2D, tex, 0)
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, 0)
        if GL.glGetError() == GL.GL_OUT_OF_MEMORY:
            raise MemoryError("it has too many splats for the graphics card's memory")

    def release(self):
        self.sorter.clear()
        self.splats = self.ordered = self.colored = self.asked = None
        self.count = 0
        if self.fbo:
            GL.glDeleteFramebuffers(1, [self.fbo])
        if self.texs:
            GL.glDeleteTextures(list(self.texs.values()))
        if self.bufs:
            GL.glDeleteBuffers(len(self.bufs), list(self.bufs.values()))
        self.bufs, self.texs, self.fbo = {}, {}, None

    # ---- the order and the colours ---------------------------------------------------------
    def _use(self, f, idx):
        self._buffer("order", idx, GL.GL_R32UI)
        self.count, self.ordered = len(idx), f
        self.orders += 1

    def update(self):
        """Take over an order the worker finished; True if there was one, so the picture needs drawing."""
        done = self.sorter.take()
        if done is None or self.splats is None or done[0] != id(self.splats):
            return False
        self._use(done[1], done[2])
        return True

    def _prepare(self, f, now):
        """now: wait for the right order (the first picture, and pictures that are saved)."""
        o = self.ordered
        if o is None or o.key != f.key:
            # after a jump, such as Reset view, the last order would show holes: wait for the right one
            if now or o is None or np.trace(o.rot.T @ f.rot) < 2.7 or o.dist != f.dist:
                self._use(f, order(self.splats, f))
            elif self.asked != f.key:
                self.sorter.ask(self.splats, f)
            self.asked = f.key
        if self.terms > 1 and self.colored != f.key:
            self.colored = f.key
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, self.fbo)
            GL.glViewport(0, 0, ROW, self.rows)
            GL.glDisable(GL.GL_BLEND)
            GL.glUseProgram(self.color)
            GL.glBindVertexArray(self.vao)
            for unit, (name, u) in enumerate((("a", "tA"), ("sh", "tSH"), ("alpha", "tAlpha"))):
                GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
                GL.glBindTexture(GL.GL_TEXTURE_BUFFER, self.texs[name])
                GL.glUniform1i(self.cloc[u], unit)
            at = f.pivot + f.rot.T @ np.array([0.0, 0.0, f.dist - f.shift]) / f.scale
            GL.glUniform3f(self.cloc["from"], *at)
            GL.glUniform1i(self.cloc["terms"], self.terms)
            GL.glUniform1i(self.cloc["count"], len(self.splats))
            GL.glDrawArrays(GL.GL_TRIANGLES, 0, 3)
            for unit in range(3):
                GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
                GL.glBindTexture(GL.GL_TEXTURE_BUFFER, 0)
            GL.glActiveTexture(GL.GL_TEXTURE0)

    def prepare(self, splats, f, now=False):
        self.upload(splats)
        self._prepare(f, now)

    def draw(self, f, eye, w, h, depth=False, at=(0, 0)):
        """Into the bound framebuffer, over what is there. depth: 1 / distance instead of the colours. at: where the
        picture's lower left corner is in it."""
        L = self.loc
        GL.glViewport(*at, w, h)
        GL.glUseProgram(self.prog)
        GL.glBindVertexArray(self.vao)
        for unit, (name, u) in enumerate((("a", "tA"), ("b", "tB"), ("c", "tC"), ("order", "tOrder"))):
            GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
            GL.glBindTexture(GL.GL_TEXTURE_BUFFER, self.texs[name])
            GL.glUniform1i(L[u], unit)
        GL.glActiveTexture(GL.GL_TEXTURE4)
        GL.glBindTexture(GL.GL_TEXTURE_2D, self.texs["color"])
        GL.glUniform1i(L["tColor"], 4)
        if bool(GL.glBindSampler):
            GL.glBindSampler(4, 0)
        GL.glUniformMatrix3fv(L["rot"], 1, True, f.rot.astype(np.float32))
        GL.glUniform1f(L["scale"], f.scale)
        GL.glUniform3f(L["pivot"], *f.pivot)
        GL.glUniform3f(L["eye"], *eye)
        GL.glUniform1f(L["shift"], f.shift)
        GL.glUniform2f(L["focal"], eye[2] * w / (2 * f.hw), eye[2] * h / (2 * f.hh))
        GL.glUniform2f(L["center"], w / 2 * (f.hw + eye[0]) / f.hw, h / 2 * (f.hh + eye[1]) / f.hh)
        GL.glUniform2f(L["vp"], w, h)
        GL.glUniform1f(L["nearest"], f.nearest)
        GL.glUniform2f(L["lean"], 1.2 * (f.hw + abs(eye[0])) / eye[2], 1.2 * (f.hh + abs(eye[1])) / eye[2])
        GL.glUniform1i(L["wantDepth"], depth)
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
        if self.count:
            GL.glDrawArraysInstanced(GL.GL_TRIANGLE_STRIP, 0, 4, self.count)
        GL.glDisable(GL.GL_BLEND)
        GL.glBindTexture(GL.GL_TEXTURE_2D, 0)
        for unit in range(4):
            GL.glActiveTexture(GL.GL_TEXTURE0 + unit)
            GL.glBindTexture(GL.GL_TEXTURE_BUFFER, 0)
        GL.glActiveTexture(GL.GL_TEXTURE0)
        GL.glBindVertexArray(0)
        GL.glUseProgram(0)
