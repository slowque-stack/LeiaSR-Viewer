# Installing the LeiaSR Viewer browser extension

The extension adds **Open in LeiaSR Viewer** to the right-click menu of pictures, videos and links in Chrome, Edge and Brave. It is not in a web store, so you load it from this folder once, in Developer mode. It takes about a minute.

## Before you start

1. Run **LeiaSR Viewer.exe** once, then close it. Each start tells Windows to open `leiasr://` links in the viewer.
2. Keep the LeiaSR Viewer folder where it is. The browser runs the extension straight from the `browser\chrome-extension` folder inside it.

## Google Chrome

1. Type `chrome://extensions` in the address bar and press **Enter**.
2. Turn on **Developer mode** (the switch at the top right).
3. Click **Load unpacked** (top left).
4. Go to your LeiaSR Viewer folder, open `browser`, select the `chrome-extension` folder and click **Select Folder**.
5. **Open in LeiaSR Viewer** now appears in the list of extensions.
6. Optional: to keep its button on the toolbar, click the puzzle-piece icon next to the address bar, then the pin next to **Open in LeiaSR Viewer**.

## Microsoft Edge

The same steps, starting at `edge://extensions`. The **Developer mode** switch is in the panel on the left.

## Brave and other Chromium browsers

The same steps, starting at `brave://extensions` (or the browser's own extensions page).

## Using it

1. On a web page, right-click a picture, a video or a link.
2. Choose **Open in LeiaSR Viewer**, then **Open in LeiaSR Viewer** (show it now) or **Add to the LeiaSR Viewer play list** (keep it for later).
3. The first time on each site, the browser asks whether to open LeiaSR Viewer. Tick **Always allow** and click **Open**.

The extension's toolbar button sends the video playing on the page, or its biggest picture.

## DuckDuckGo

DuckDuckGo can't add this extension. Use the bookmark button instead:

1. Open `browser\duckduckgo-button.html` in DuckDuckGo (drag the file onto the browser window).
2. Show the bookmarks bar with **Ctrl+Shift+B**.
3. Drag the blue **Open in LeiaSR Viewer** button onto the bookmarks bar.
4. On a page with a picture or video, click that bookmark.

## If something goes wrong

| Problem | What to do |
| --- | --- |
| Nothing happens when you choose Open | Run LeiaSR Viewer.exe once, then try again. |
| The browser says the folder has no manifest | Select the `chrome-extension` folder itself, not `browser` or a file inside it. |
| A notice asks you to turn off developer-mode extensions | Click **Not now** or close the notice. **Turn off extensions** switches this one off too. |
| The extension stopped working after you moved or updated the viewer | Remove it on the extensions page and load the `chrome-extension` folder again from its new place, or click the extension's reload arrow. |
| A message on the page says the video can't be opened by its address | The site streams its video in pieces (Netflix and the like; YouTube works), so there is no single file the viewer can open. |

To stop browsers from opening LeiaSR Viewer, remove the extension on the extensions page and run `"LeiaSR Viewer.exe" --unregister`.
