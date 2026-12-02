import { el, previewReadSignal, translate } from "./api";
import { filesT } from "./copy";
import type { ArtifactRow } from "./types";
import "./audio.css";

/** H-100: the audio files the viewer plays, by name (the server's `audio` renderer). */
export const AUDIO_EXT = /\.(wav|mp3|ogg|oga|opus|flac|m4a|aac|weba)$/i;

/**
 * H-100: an audio Artifact opens in the browser's own `<audio>` player.
 *
 * The source is the same exact-version, same-origin URL the download entry
 * uses, so the workbench CSP needs nothing new: `media-src` is not declared
 * and falls back to `default-src 'self'`, which admits this URL and no
 * `blob:` or `data:` source. The element streams with `preload="metadata"`
 * instead of reading the whole file through the preview budget, and the
 * view's read signal (closing or replacing the viewer) stops the stream.
 * A file the browser cannot decode says so and keeps the download.
 */
export function renderAudioPreview(content: HTMLElement, a: ArtifactRow, url: string): void {
  const wrap = el("div", "renderer-audio");
  const audio = el("audio");
  audio.controls = true;
  audio.preload = "metadata";
  audio.setAttribute("aria-label", a.filename || "audio");
  const fail = (): void => {
    if (wrap.querySelector(".renderer-audio-error")) return;
    const note = el("div", "renderer-note renderer-audio-error", filesT("viewer.audio.unplayable"));
    note.setAttribute("role", "alert");
    wrap.appendChild(note);
  };
  audio.addEventListener("error", fail);
  audio.src = url;
  wrap.appendChild(audio);
  const download = el("a", "outline-btn small renderer-audio-download", translate("common.download"));
  download.href = url;
  download.setAttribute("download", a.filename || "audio");
  wrap.appendChild(download);
  content.appendChild(wrap);
  const signal = previewReadSignal(content);
  if (signal) {
    signal.addEventListener(
      "abort",
      () => {
        audio.removeEventListener("error", fail);
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      },
      { once: true },
    );
  }
}
