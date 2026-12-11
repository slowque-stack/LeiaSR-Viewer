// Open in LeiaSR Viewer: hands pictures, videos and links to the viewer through leiasr:// links.
// The viewer registers leiasr:// with Windows when it starts, so run it once before using this.

const MEDIA_EXT = /\.(jpe?g|png|webp|bmp|gif|tiff?|jps|mpo|heic|avif|mp4|m4v|mkv|webm|mov|avi|wmv|ts|m2ts|mpe?g|flv|m3u8|mpd)(\?|#|$)/i;
const SENDABLE = /^(https?|rtsps?|rtmps?|srt|udp|tcp|rtp):\/\//i;
// Video sites the viewer reads itself (with yt-dlp): their page is sent instead of the player's pieces.
const VIDEO_PAGE = /^https?:\/\/([^\/?#]+\.)?(youtube\.com|youtu\.be|youtube-nocookie\.com)(\/|$)/i;

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "open", title: "Open in LeiaSR Viewer", contexts: ["image", "video", "link"] });
    chrome.contextMenus.create({ id: "playlist", title: "Add to the LeiaSR Viewer play list", contexts: ["image", "video", "link"] });
  });
});

// A thumbnail inside a link usually links to the full-size picture: take the link then.
function chosenUrl(info) {
  if (info.mediaType === "video" && VIDEO_PAGE.test(info.pageUrl || "") && !info.linkUrl) return info.pageUrl;
  if (info.mediaType && info.srcUrl) {
    if (info.linkUrl && MEDIA_EXT.test(info.linkUrl)) return info.linkUrl;
    return info.srcUrl;
  }
  return info.linkUrl || info.srcUrl || "";
}

function viewerLink(url, page, action) {
  return "leiasr://open/?url=" + encodeURIComponent(url) +
    "&ref=" + encodeURIComponent(/^https?:/i.test(page || "") ? page : "") + "&do=" + action;
}

// Shown in the page for a few seconds (runs inside the page).
function toast(text) {
  const id = "leiasr-viewer-toast";
  document.getElementById(id)?.remove();
  const d = document.createElement("div");
  d.id = id;
  d.textContent = text;
  d.style.cssText = "position:fixed;z-index:2147483647;right:16px;bottom:16px;max-width:420px;" +
    "padding:10px 14px;border-radius:8px;background:#202124;color:#fff;font:14px/1.4 system-ui,sans-serif;" +
    "box-shadow:0 4px 16px rgba(0,0,0,.35)";
  document.documentElement.appendChild(d);
  setTimeout(() => d.remove(), 6000);
}

// Opening the leiasr:// link from the page lets Chrome offer "Always allow <site>" in its prompt.
function go(link) { location.href = link; }

async function inPage(tab, func, args) {
  try {
    const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func, args });
    return { ok: true, value: res && res.result };
  } catch (e) {
    return { ok: false };  // chrome:// pages, the Web Store, PDFs: scripts can't run there
  }
}

async function tell(tab, text) {
  const r = await inPage(tab, toast, [text]);
  if (!r.ok) console.warn("LeiaSR Viewer:", text);
}

async function send(tab, url, page, action) {
  if (url.startsWith("blob:") || url.startsWith("data:")) {
    await tell(tab, "LeiaSR Viewer: this picture or video only exists inside the page, so it can't be " +
      "opened by its address. Save it first (right-click > Save as), then open the file in the viewer.");
    return;
  }
  if (!SENDABLE.test(url)) {
    await tell(tab, "LeiaSR Viewer can only open web links and network streams.");
    return;
  }
  const link = viewerLink(url, page, action);
  const r = await inPage(tab, go, [link]);
  if (!r.ok) await chrome.tabs.update(tab.id, { url: link });
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (!tab) return;
  send(tab, chosenUrl(info), info.pageUrl || tab.url, info.menuItemId === "playlist" ? "playlist" : "open");
});

// The toolbar button: the page itself if it is a picture, video or stream, else the video
// playing on it, else its biggest picture.
function findMedia() {
  const type = document.contentType || "";
  if (/^(image|video)\//.test(type)) return location.href;
  const real = (u) => u && !u.startsWith("blob:") && !u.startsWith("data:") ? u : "";
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  const videos = [...document.querySelectorAll("video")]
    .map((v) => ({ v, url: real(v.currentSrc) || real(v.src) || real(v.querySelector("source")?.src) }))
    .filter((x) => x.url && area(x.v) > 0)
    .sort((a, b) => (b.v.paused ? 0 : 1) - (a.v.paused ? 0 : 1) || area(b.v) - area(a.v));
  if (videos.length) return videos[0].url;
  const imgs = [...document.images]
    .filter((i) => real(i.currentSrc || i.src) && i.naturalWidth >= 200 && i.naturalHeight >= 200 && area(i) > 0)
    .sort((a, b) => area(b) - area(a));
  if (imgs.length) return imgs[0].currentSrc || imgs[0].src;
  if (document.querySelector("video")) return "blob:";  // a streaming site's player
  return "";
}

chrome.action.onClicked.addListener(async (tab) => {
  if (tab.url && (MEDIA_EXT.test(tab.url) || VIDEO_PAGE.test(tab.url) || /^(rtsps?|rtmps?|srt|udp|tcp|rtp):/i.test(tab.url))) {
    return send(tab, tab.url, "", "open");
  }
  const r = await inPage(tab, findMedia, []);
  if (!r.ok) return;
  if (!r.value) {
    return tell(tab, "LeiaSR Viewer: no picture or video found on this page. Right-click one and " +
      "choose Open in LeiaSR Viewer.");
  }
  if (r.value === "blob:") {
    return tell(tab, "LeiaSR Viewer: this site's video player streams its video in pieces, so the " +
      "viewer can't open it by its address.");
  }
  send(tab, r.value, tab.url, "open");
});
