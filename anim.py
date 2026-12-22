"""
Playing a 3D model's animations: the takes (clips) in its file, the bones and objects they move, and the parts of the
model that follow them. The file readers (fbx_file.FbxAnimation, GltfAnimation below) say how each node of the file is
placed at a time; this works out, for each moving part, a few matrices: its bones' (a skeleton) or its own (an object
that moves). The graphics card bends the part with them each frame (model_view.py, the "bones" texture), so only those
matrices go to it, not the model.

Each moving part keeps its points as the file has them (extra["rest"], extra["rnrm"]) and, for every vertex, the bones that
move it and how much (extra["joints"], extra["weights"]; MOST_BONES each). Its pos and nrm are the pose last baked (bake),
for what reads the model on the CPU: saving it, measuring it.
"""

import numpy as np

from model3d import _unit

MOST_BONES = 4  # bones that move one vertex; the weakest others are dropped
SEAM = 0.3  # seconds: a take whose end isn't its start goes over into its start in this long, so it loops without a jump


def strongest(n, vertex, bone, weight, rest_bone):
    """Lists of (vertex, bone, weight) -> joints and weights (n, MOST_BONES), the strongest first and adding up to 1.
    A vertex no bone holds goes with rest_bone (the mesh's own place)."""
    joints = np.full((n, MOST_BONES), rest_bone, np.float32)
    weights = np.zeros((n, MOST_BONES), np.float32)
    ok = (vertex >= 0) & (vertex < n) & np.isfinite(weight) & (weight > 0)
    vertex, bone, weight = vertex[ok], bone[ok], weight[ok]
    if len(vertex):
        order = np.lexsort((-weight, vertex))
        vertex, bone, weight = vertex[order], bone[order], weight[order]
        rank = np.arange(len(vertex)) - np.searchsorted(vertex, vertex)
        keep = rank < MOST_BONES
        joints[vertex[keep], rank[keep]] = bone[keep]
        weights[vertex[keep], rank[keep]] = weight[keep]
    return normalized(joints, weights, rest_bone)


def normalized(joints, weights, rest_bone):
    total = weights.sum(1, keepdims=True)
    weights = np.where(total > 1e-6, weights / np.maximum(total, 1e-6), 0.0).astype(np.float32)
    none = total[:, 0] <= 1e-6
    weights[none, 0], joints[none, 0] = 1.0, rest_bone
    return joints.astype(np.float32), weights


class Animation:
    """What readers fill in: clips, and nodes(), parent(key) and local(key, moves, t) for their file's nodes."""

    def __init__(self, unit=None):
        self.unit = np.eye(4) if unit is None else unit  # from the file's units to metres
        self.clips = []  # (name, seconds long, moves): moves is the reader's, {node: ...} for the nodes it moves
        self.rigs = []   # how each mesh moves: {"node", "geo", "bones", "offsets", "palette"}
        self.parts = []  # the model's parts that move
        self.baked = True
        self._moving = None
        self.seams = {}  # clip -> whether its end is its start

    # ---- for the readers --------------------------------------------------------------------
    def nodes(self):
        raise NotImplementedError

    def parent(self, key):
        raise NotImplementedError

    def local(self, key, moves, t):
        raise NotImplementedError

    def join(self):
        """Clips that move none of the same nodes are parts of one scene, as some exporters write them (an animation for
        each object): they play together. Clips that move the same nodes (walk, run) are kept apart."""
        if len(self.clips) < 2:
            return
        seen = set()
        for _, _, moves in self.clips:
            if seen & set(moves):
                return
            seen |= set(moves)
        names = [c[0] for c in self.clips]
        moves = {}
        for c in self.clips:
            moves.update(c[2])
        self.clips = [(" + ".join(names) if len(names) <= 3 else "%d animations together" % len(names),
                       max(c[1] for c in self.clips), moves)]
        self._moving = None

    def moving(self):
        """The nodes that move in any clip, with all that hang on them."""
        if self._moving is None:
            keys, out = set(k for _, _, moves in self.clips for k in moves), set()
            for k in self.nodes():
                seen, at = set(), k
                while at is not None and at not in seen:
                    if at in keys:
                        out.add(k)
                        break
                    seen.add(at)
                    at = self.parent(at)
            self._moving = out
        return self._moving

    def rig(self, node, geo, bones=None, offsets=None):
        """How one mesh moves, or None if it stands still. node: where it hangs, geo: from its points to that node.
        bones: the nodes of its skeleton, offsets: for each, from the mesh's points to the bone's at rest."""
        if not bones and node not in self.moving():
            return None
        r = {"node": node, "geo": np.asarray(geo, float), "bones": list(bones or []),
             "offsets": np.asarray(offsets if bones else np.zeros((0, 4, 4)), float), "palette": None}
        self.rigs.append(r)
        return r

    @staticmethod
    def extra(rig, rest, rnrm, joints=None, weights=None):
        """The numbers a moving part keeps for each vertex. Without a skeleton, all go with the mesh's own place."""
        n = len(rest)
        if joints is None:
            joints, weights = np.zeros((n, MOST_BONES), np.float32), np.zeros((n, MOST_BONES), np.float32)
            weights[:, 0] = 1.0
            joints[:, 0] = len(rig["bones"])
        return {"rest": np.asarray(rest, np.float64), "rnrm": np.asarray(rnrm, np.float64),
                "joints": np.asarray(joints, np.float32), "weights": np.asarray(weights, np.float32)}

    # ---- playing ------------------------------------------------------------------------------
    def pose(self, model, clip, t):
        """Each rig's matrices at t seconds into the clip, looping: its bones', then its own; from its points to the model's
        place as drawn (its middle at 0). The model's parts get there when the graphics card draws them, or when baked."""
        clip = clip % len(self.clips)
        name, length, moves = self.clips[clip]
        t = t % length
        fade = min(SEAM, 0.25 * length)
        k = (t - (length - fade)) / fade if fade > 0.0 and t > length - fade else 0.0
        if k > 0.0 and self.seams.get(clip) is None:
            self.seams[clip] = self._seamless(model, clip)
        if k > 0.0 and not self.seams[clip]:
            k = k * k * (3.0 - 2.0 * k)  # eased in and out
            local = lambda key: _blend(self.local(key, moves, t), self.local(key, moves, 0.0), k)
        else:
            local = lambda key: self.local(key, moves, t)
        self._palettes(model, local)
        self.baked = False
        model.posed += 1

    def _seamless(self, model, clip):
        """Whether the clip ends where it starts, so that looping it shows no jump."""
        name, length, moves = self.clips[clip]
        ends = []
        for t in (length - 1e-6, 0.0):
            self._palettes(model, lambda key: self.local(key, moves, t))
            ends.append([r["palette"].copy() for r in self.rigs])
        reach = max(float(getattr(model, "radius", 1.0)), 1e-6)
        return all(np.abs(a[:, :, 3] - b[:, :, 3]).max() < 0.01 * reach and np.abs(a[:, :, :3] - b[:, :, :3]).max() < 0.02
                   for a, b in zip(*ends) if len(a))

    def _palettes(self, model, local):
        worlds = {}

        def world(key, depth=0):
            if key in worlds:
                return worlds[key]
            up = self.parent(key) if depth < 256 else None
            w = (world(up, depth + 1) if up is not None else np.eye(4)) @ local(key)
            worlds[key] = w
            return w

        mid = np.eye(4)
        mid[:3, 3] = -np.asarray(model.center, float)
        to = mid @ self.unit
        for r in self.rigs:
            own = to @ (world(r["node"]) if r["node"] is not None else np.eye(4)) @ r["geo"]
            mats = [to @ world(b) for b in r["bones"]]
            mats = (np.stack(mats) @ r["offsets"] if mats else np.zeros((0, 4, 4)))
            pal = np.concatenate([mats, own[None]])[:, :3, :]
            r["palette"] = np.ascontiguousarray(np.nan_to_num(pal, posinf=0.0, neginf=0.0), np.float32)

    def bake(self, model):
        """The moving parts' pos and nrm in the pose last worked out, on the CPU."""
        if self.baked:
            return
        for p in self.parts:
            pal = p.rig["palette"]
            j = np.clip(p.extra["joints"].astype(np.int64), 0, len(pal) - 1)
            blend = np.einsum("nk,nkij->nij", p.extra["weights"], pal[j].astype(np.float64))
            pos = np.einsum("nij,nj->ni", blend[:, :, :3], p.extra["rest"]) + blend[:, :, 3]
            p.pos[:len(pos)] = np.nan_to_num(pos, posinf=0.0, neginf=0.0)
            if p.nrm is not None:
                p.nrm[:len(pos)] = _unit(np.nan_to_num(np.einsum("nij,nj->ni", blend[:, :, :3], p.extra["rnrm"])))
        self.baked = True

    def fit(self, model, samples=12):
        """Measure the model over all its clips, so that it fits the screen however it moves; then the first pose."""
        old = np.asarray(model.center, float)
        lo, hi, pts = np.full(3, np.inf), np.full(3, -np.inf), []
        still = [p for p in model.parts if p not in self.parts]
        for p in still:
            used = p.pos if p.points else p.pos[p.idx]
            lo, hi = np.minimum(lo, used.min(0) + old), np.maximum(hi, used.max(0) + old)
            pts.append(used[::max(1, len(used) // 2000)] + old)
        for c, (_, length, _) in enumerate(self.clips[:16]):
            for k in range(samples):
                self.pose(model, c, length * k / samples)
                self.bake(model)
                for p in self.parts:
                    lo, hi = np.minimum(lo, p.pos.min(0) + old), np.maximum(hi, p.pos.max(0) + old)
                    pts.append(p.pos[::max(1, len(p.pos) // 500)] + old)
        if not np.isfinite(lo).all() or not np.isfinite(hi).all():
            lo, hi = old - model.box, old + model.box
        mid = (lo + hi) / 2.0
        shift = (old - mid).astype(np.float32)
        for p in still:
            p.pos += shift
            p.center = p.center + shift
        pts = np.concatenate(pts) - mid
        r = float(np.sqrt((pts ** 2).sum(1).max())) if len(pts) else 0.0
        model.center, model.box = mid, np.maximum((hi - lo) / 2.0, 1e-6)
        model.radius = r if np.isfinite(r) and r > 0.0 else 1.0
        model.sample = model.sample + shift
        self.pose(model, 0, 0.0)
        self.bake(model)
        for p in self.parts:
            p.center = (p.pos.min(0) + p.pos.max(0)) / 2.0


def _quat(r):
    """A rotation matrix -> its quaternion (x, y, z, w)."""
    t = np.trace(r)
    if t > 0.0:
        s = 2.0 * np.sqrt(t + 1.0)
        q = [(r[2, 1] - r[1, 2]) / s, (r[0, 2] - r[2, 0]) / s, (r[1, 0] - r[0, 1]) / s, 0.25 * s]
    else:
        i = int(np.argmax(np.diag(r)))
        j, k = (i + 1) % 3, (i + 2) % 3
        s = 2.0 * np.sqrt(max(1.0 + r[i, i] - r[j, j] - r[k, k], 1e-12))
        q = [0.0, 0.0, 0.0, (r[k, j] - r[j, k]) / s]
        q[i], q[j], q[k] = 0.25 * s, (r[j, i] + r[i, j]) / s, (r[k, i] + r[i, k]) / s
    return _unit(np.array(q, float))


def _rot(q):
    x, y, z, w = _unit(np.asarray(q, float))
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _blend(a, b, k):
    """Between two placements of a node (move, turn and size; no shear): k of the way from a to b."""
    if k <= 0.0:
        return a
    sa, sb = np.linalg.norm(a[:3, :3], axis=0), np.linalg.norm(b[:3, :3], axis=0)
    if not (sa > 1e-9).all() or not (sb > 1e-9).all():
        return b if k >= 0.5 else a
    ra, rb = a[:3, :3] / sa, b[:3, :3] / sb
    flip = np.linalg.det(ra) < 0  # mirrored: turn the mirror out and back in
    if flip != (np.linalg.det(rb) < 0):
        return b if k >= 0.5 else a
    if flip:
        sa, sb, ra, rb = -sa, -sb, -ra, -rb
    out = np.eye(4)
    out[:3, :3] = _rot(_slerp(_quat(ra), _quat(rb), k)) * (sa + (sb - sa) * k)[None]
    out[:3, 3] = a[:3, 3] + (b[:3, 3] - a[:3, 3]) * k
    return out


# ---- glTF ------------------------------------------------------------------------------------
def _slerp(a, b, k):
    """Between two rotations (x, y, z, w), the short way."""
    d = float(np.dot(a, b))
    if d < 0.0:
        b, d = -b, -d
    if d > 0.9995:
        q = a + (b - a) * k
    else:
        th = np.arccos(min(d, 1.0))
        q = (np.sin((1 - k) * th) * a + np.sin(k * th) * b) / np.sin(th)
    return q / max(float(np.linalg.norm(q)), 1e-12)


class GltfAnimation(Animation):
    """glTF's animations: for each node, its translation, rotation (quaternions) and scale at key times, linear, step
    or cubic spline (followed in straight lines between its keys, which most files have one a frame of). Morph target
    weights aren't played."""

    def __init__(self, g, nodes, notes):
        super().__init__()
        from model3d import _node_matrix
        self.g, self.nodes_, self.ups, self.rest = g, nodes, {}, {}
        for i, n in enumerate(nodes):
            for c in n.get("children", []):
                if isinstance(c, int) and 0 <= c < len(nodes) and c not in self.ups:
                    self.ups[c] = i
            self.rest[i] = (np.array(n.get("translation", (0, 0, 0)), float), np.array(n.get("rotation", (0, 0, 0, 1)), float),
                            np.array(n.get("scale", (1, 1, 1)), float), _node_matrix(n) if "matrix" in n else None)
        morphs = False
        for k, a in enumerate(g.list("animations")):
            moves, lo, hi = {}, np.inf, 0.0
            samplers = a.get("samplers", [])
            for ch in a.get("channels", []):
                tg, path = ch.get("target", {}), ch.get("target", {}).get("path")
                node = tg.get("node")
                if path == "weights":
                    morphs = True
                    continue
                if path not in ("translation", "rotation", "scale") or not isinstance(node, int) or not 0 <= node < len(nodes):
                    continue
                s = samplers[ch["sampler"]]
                times = np.asarray(g.accessor(s["input"]), float).reshape(-1)
                vals = np.asarray(g.accessor(s["output"]), float)
                if vals.dtype.kind in "iu":
                    vals = vals / float(np.iinfo(vals.dtype).max)
                width = 4 if path == "rotation" else 3
                vals = vals.reshape(-1, width) if vals.size % width == 0 else None
                how = s.get("interpolation", "LINEAR")
                if vals is not None and how == "CUBICSPLINE" and len(vals) == 3 * len(times):
                    vals = vals[1::3]  # in-tangent, value, out-tangent: the values
                if vals is None or not len(times) or len(vals) != len(times) or not np.isfinite(times).all():
                    continue
                order = np.argsort(times, kind="stable")
                moves.setdefault(node, {})[path] = (times[order], vals[order], how == "STEP")
                lo, hi = min(lo, float(times.min())), max(hi, float(times.max()))
            if moves:  # from its first key: a file whose keys start later would stand still for a moment at each loop
                for m in moves.values():
                    for path, (times, vals, step) in m.items():
                        m[path] = (times - lo, vals, step)
                self.clips.append((a.get("name") or "Animation %d" % (k + 1), max(hi - lo, 1e-3), moves))
        if morphs and self.clips:
            notes.append("its shape changes (morph targets) aren't played")

    def nodes(self):
        return range(len(self.nodes_))

    def parent(self, key):
        return self.ups.get(key)

    def local(self, key, moves, t):
        tr, rot, sc, mat = self.rest[key]
        m = moves.get(key)
        if not m:
            if mat is not None:
                return mat
        else:
            for path, (times, vals, step) in m.items():
                if len(times) == 1 or t <= times[0]:
                    v = vals[0]
                elif t >= times[-1]:
                    v = vals[-1]
                else:
                    i = int(np.searchsorted(times, t, "right")) - 1
                    k = 0.0 if step else (t - times[i]) / max(times[i + 1] - times[i], 1e-12)
                    v = _slerp(vals[i], vals[i + 1], k) if path == "rotation" else vals[i] + (vals[i + 1] - vals[i]) * k
                if path == "translation":
                    tr = v
                elif path == "rotation":
                    rot = v
                else:
                    sc = v
        x, y, z, w = _unit(np.asarray(rot, float))
        out = np.eye(4)
        out[:3, :3] = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                                [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]) * np.asarray(sc, float)[None]
        out[:3, 3] = tr
        return out
