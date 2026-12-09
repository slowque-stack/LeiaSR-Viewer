"""
Apple Depth Pro 2 helper process: depth maps for the viewer's 2D photos and videos.

Like sharp_worker.py, it runs in a separate Python that has PyTorch with CUDA and Apple's
Depth Pro 2 code (for example Stereo3D Studio's), so the viewer itself needs neither, and the
model loads once.

    python depthpro_worker.py --code <folder holding 'depth_pro_2'> --checkpoint depthpro2-h-....pt

Binary messages on stdin / stdout, each a 4-byte little-endian length, a JSON header, then data:
  -> {"op": "depth", "h": H, "w": W, "stream": id or null} + H*W*3 bytes RGB (already at work size,
     sides multiples of 32)
  <- {"ok": true, "h": H, "w": W, "ms": t} + H*W float32: inverse depth (bigger = nearer)
  -> {"op": "end", "stream": id}: forget a video's frame cache
Frames of one video share a stream id: Depth Pro 2 then attends the frames before each one,
which keeps the depth steady over time. Single pictures have no stream.
"""

import argparse
import json
import os
import struct
import sys
import time
import traceback
from collections import OrderedDict

CACHE_WINDOW = 16  # frames attended together (Depth Pro 2's default)
MAX_STREAMS = 4    # videos at once: one playing, one exporting, ...
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)


def read_msg(f):
    n = f.read(4)
    if len(n) < 4:
        return None, None
    head = json.loads(f.read(struct.unpack("<I", n)[0]))
    size = head.get("bytes", 0)
    data = f.read(size) if size else b""
    return head, data


def write_msg(f, head, data=b""):
    head = dict(head, bytes=len(data))
    raw = json.dumps(head).encode()
    f.write(struct.pack("<I", len(raw)) + raw + data)
    f.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True)
    ap.add_argument("--checkpoint", required=True)
    a = ap.parse_args()
    out, inp = sys.stdout.buffer, sys.stdin.buffer
    sys.stdout = sys.stderr  # stray prints must not corrupt the message stream

    sys.path.insert(0, a.code)
    import numpy as np
    import torch
    from depth_pro_2.model import PRESETS, DepthPro2
    from depth_pro_2.network.encoder import KVCache

    name = os.path.basename(a.checkpoint).lower()
    preset = next((p for p in PRESETS if name.startswith(p)), None)
    if preset is None:
        write_msg(out, {"ready": False, "error": "not a Depth Pro 2 checkpoint: %s" % name})
        return
    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    t = time.perf_counter()
    cfg = PRESETS[preset]
    net = DepthPro2(backbone_preset=cfg.backbone_preset, reassembled_blocks=cfg.reassembled_blocks,
                    cross_frame_blocks=cfg.cross_frame_blocks, dims_reassemble=cfg.dims_reassemble,
                    dim_decoder=cfg.dim_decoder, fov=False,  # relative depth is enough: no focal head
                    precision=torch.bfloat16 if dev.type == "cuda" else torch.float32)
    state = torch.load(a.checkpoint, map_location="cpu", weights_only=True)
    net.load_state_dict({k: v for k, v in state.items() if not k.startswith("fov.")})
    del state
    net = net.to(dev).eval()
    mean = torch.tensor(MEAN, device=dev).view(1, 3, 1, 1)
    std = torch.tensor(STD, device=dev).view(1, 3, 1, 1)
    gpu = torch.cuda.get_device_name(dev) if dev.type == "cuda" else "CPU"
    write_msg(out, {"ready": True, "device": gpu, "preset": preset, "ms": round((time.perf_counter() - t) * 1000)})

    streams = OrderedDict()  # stream id -> (KVCache, frame size)
    while True:
        head, data = read_msg(inp)
        if head is None:
            break
        try:
            if head["op"] == "end":
                streams.pop(head.get("stream"), None)
                write_msg(out, {"ok": True})
                continue
            t = time.perf_counter()
            h, w = head["h"], head["w"]
            rgb = np.frombuffer(data, np.uint8).reshape(h, w, 3)
            cache = None
            sid = head.get("stream")
            if sid is not None:
                c = streams.pop(sid, None)
                if c is None or c[1] != (h, w):  # a new video, or its size changed
                    c = (KVCache(CACHE_WINDOW), (h, w))
                streams[sid] = c
                while len(streams) > MAX_STREAMS:
                    streams.popitem(last=False)
                cache = c[0]
            with torch.inference_mode():
                x = torch.from_numpy(rgb.copy()).to(dev).permute(2, 0, 1)[None].float() / 255.0
                d = net.predict_inverse_depth((x - mean) / std, cache)[0].float()
                d = torch.nan_to_num(d.clamp(min=0), nan=0.0, posinf=0.0)
                res = d.cpu().numpy().astype(np.float32)
            write_msg(out, {"ok": True, "h": h, "w": w, "ms": round((time.perf_counter() - t) * 1000)}, res.tobytes())
        except Exception as e:
            traceback.print_exc()
            write_msg(out, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


if __name__ == "__main__":
    main()
