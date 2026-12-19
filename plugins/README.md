# Writing a plugin for LeiaSR Viewer

A plugin changes the pictures, videos and streams the viewer shows: upscaling, denoising, colours, segmentation, better depth, and so on. It is a folder with two files:

```
my-plugin/
  plugin.json     what it is called, how it runs, its settings
  plugin.py       the code
```

Put the folder in `%APPDATA%\LeiaSR Viewer\plugins` (**Open folder** in the Plugins window, `J`), press **Look again**, and turn it on. To share it, zip the folder: others add it with **Install…**.

The plugins beside this file are working examples:

| Folder | Shows |
|---|---|
| `enhance` | Plain image processing with OpenCV. Start here. |
| `upscale_onnx` | An ONNX model on the GPU, in the viewer's own process |
| `upscale_torch` | A PyTorch model, in another program's Python |
| `upscale_seedvr` | Another program's own code (SeedVR), in its own Python |
| `subject` | Segmentation that changes the picture and its depth map |
| `sam3d` | An action with a window of its own, that makes 3D models from the picture and opens them |
| `world_gen` | Actions that start another program (Windows PowerShell, with `world.ps1`) and open the 3D world it writes |
| `worldgen_ai` | Actions that run another app's own Python (WorldGen's, with `make_world.py`) for minutes, and open the Gaussian splats or mesh it saves |
| `ollama_chat` | A chat window that stays open (Ollama, YouTube and picture searches) and opens what you pick with `ctx.show` while it does; its id puts an AI search button in the bar under the picture |

## The smallest one

`plugin.json`

```json
{"api": 1, "id": "negative", "name": "Negative"}
```

`plugin.py`

```python
class Plugin:
    def __init__(self, ctx):
        pass

    def image(self, rgb, p, info):
        return 255 - rgb
```

## What the code does

The class must be named `Plugin`. It has `image`, `depth` or both:

| Method | Called | Gets | Returns |
|---|---|---|---|
| `image(rgb, p, info)` | before the depth map is made | the picture | the new picture, or `None` for no change |
| `depth(rgb, depth, p, info)` | after the depth map is made | the picture and its depth map | the new depth map, or `(picture, depth map)`; `None` in place of either for no change |
| `close()` (optional) | when it is turned off | | |

- **`rgb`** is a NumPy array, `uint8`, with the shape `(height, width, 3)`. You may write to it. You may return another size, such as a bigger one, but with the same proportions.
- **`depth`** is `float32`, `(height, width)`, from 0 (far) to 1 (near). It can be smaller than the picture.
- **`p`** has the values of your settings, by key.
- **`info`** tells you what the picture is:
  - `eye`: `"mono"`, or `"left"` and `"right"` for the two views of a stereo file. Those come one after the other.
  - `video`: whether it is a frame of a video, camera or stream.
  - `stream`, `frame`: a number for the video and for the frame in it, so you can remember things from one frame to the next. Frames can be skipped when the processing is slower than the video.
  - `path`: the file or link.

Stereo files have no depth map, so `depth` isn't called for them.

## Actions

A plugin can also have commands that you start yourself, such as "make a 3D model of this". They are buttons in the Plugins window, under the plugin's name, once it is on. List them in `plugin.json`, and add an `action` method:

```json
"actions": [{"key": "make", "label": "Make 3D…", "help": "a line under the button"}]
```

```python
    def action(self, key, rgb, p, info):
        ...
        return {"open": [path], "layers": True, "note": "Made it", "params": {"steps": 30}}
```

- An action that needs no picture, such as one that makes something new, says `"picture": false` in `plugin.json`: it can then be started with nothing open, and gets `None` as `rgb` when nothing is.
- **`key`** says which action was pressed. **`rgb`** is the picture on screen, as F12 copies it: the frame you see of a video, the left view of a stereo file. **`p`** has your settings. **`info`** has `path`, and also `window`, the viewer's window handle, and `colors`, the viewer's colours by name (`bg`, `fg`, `btn`, `btn_hi`, `on`, `on_fg`, `field`, `track`, `accent`, `dim`, `bad`, `theme`), for windows of your own.
- It may take as long as it needs, with no time limit, and show windows. Show them only from a `"process"` plugin, in `action` itself (tkinter works): in the viewer's process they would get in the way of its own. The viewer goes on meanwhile.
- It returns `None`, or a dict with any of: `open`, files or web links for the viewer to open (pictures, videos, 3D models, scenes); `layers`, `true` to open them as new layers, `false` to open the first in place of what is on screen; `note`, a few words to show; `params`, new values of your settings, to keep them.

While an action runs, it can have the viewer open things at once, and go on: `ctx.show(open, layers=False, note="")`, with files or web links (pictures, videos, YouTube pages) in `open`. It works from any thread, so a window can open what you pick in it while it stays open.

A plugin with only actions sets `"pictures": false` in `plugin.json`, so that pictures don't go through it. 3D models don't go through plugins at all, and Apple SHARP scenes are made from the original photo.

Plugins run from the top of the list to the bottom: first every `image`, then the AI depth, then every `depth`. One call is made to a plugin at a time, but not always from the same thread.

When something goes wrong, raise an exception with a message the user can act on. The viewer shows it and goes on without your plugin. While saving a file it stops instead, so that no file is written without the processing.

## `ctx`

| | |
|---|---|
| `ctx.folder` | your plugin's folder |
| `ctx.data` | a folder where you may keep files, such as downloaded models |
| `ctx.log(text)` | writes to the log |
| `ctx.show(open, layers, note)` | while an action runs: the viewer opens these files or web links now, see [Actions](#actions) |
| `ctx.session(path, shape)` | an ONNX Runtime session on the GPU. Give the input's shape when the model leaves it open: DirectML is much faster with a fixed one. |
| `ctx.tiled(rgb, fn, tile, overlap, fixed)` | puts a picture through `fn` in pieces, for models that can't take all of it |

## `plugin.json`

| Key | |
|---|---|
| `id` | needed. Letters, digits, `-` and `_` |
| `api` | `1` |
| `name`, `version`, `author`, `description` | shown in the Plugins window |
| `entry` | the code's file, `plugin.py` when left out |
| `runtime` | `"inline"` (the default) or `"process"`, see below |
| `video` | whether it is on for videos at first; `true` when left out. Use `false` for anything slow. |
| `needs` | for `"process"`: which packages the Python must have, in words |
| `pythons` | for `"process"`: where its Python may be, a list of paths to `python.exe`; `%VARIABLES%` are filled in |
| `actions` | commands, see [Actions](#actions) |
| `pictures` | `false` for a plugin that has only actions; `true` when left out |
| `timeout` | for `"process"`: seconds one call may take, 120 when left out |
| `params` | the settings, a list |

Each setting has a `key`, a `label`, a `default`, an optional `help` line, and a `type`:

| `type` | Also |
|---|---|
| `float`, `int` | `min`, `max`, `step`: a slider |
| `bool` | a tick box |
| `choice` | `choices`: a list of texts |
| `file` | `filter`, such as `"*.onnx *.pth"` |
| `text` | `choices`, if it is to be picked from a list: texts, or pairs of `[value, what the list says]`; or `choices_from`: `"voices"`, the voices Windows reads with. `empty` is what the list says for no text. A viewer before 1.36 shows a box to type in. |

## Inline or in its own process

**`"inline"`** runs in the viewer. It is the fastest, and needs nothing installed. It can import NumPy, OpenCV (`cv2`), ONNX Runtime, Pillow and the parts of Python's standard library that the packaged viewer includes. A crash in native code takes the viewer with it.

**`"process"`** runs in another Python, so it can use PyTorch or anything else installed there, and a crash or a hang only ends the plugin. The code is the same. The viewer uses the first of these Pythons that exists:

1. the one picked in the Plugins window
2. a `.venv`, `venv`, `python` or `python_embeded` folder in the plugin's folder
3. the first of `"pythons"` in its `plugin.json` that exists
4. `"plugin_python"` in `settings.json`
5. Stereo3D Studio's

That Python needs NumPy. What the plugin prints goes to `%APPDATA%\LeiaSR Viewer\plugin-logs\<id>.log`.

Import your own other files with `from . import other`.

After changing the code, turn the plugin off and on again to load it anew.
