"""Caption capture through Windows UI Automation (Chrome's accessibility tree).

Findings from testing on Windows 11 + Chrome (see README "Accessibility
investigation"):

* Chrome exposes its *browser UI* (toolbar, tabs) to UIA at all times.
* Chrome exposes *web page content* only when renderer accessibility is on.
  On the test machine the page Document node was empty (0x0 rect, no
  children) for a normal Chrome session, and neither UIA queries nor MSAA
  ``AccessibleObjectFromWindow`` calls switched it on.
* Web content becomes available when the user enables it in
  ``chrome://accessibility`` (global "Web accessibility" toggle) or starts
  Chrome with ``--force-renderer-accessibility``. Both keep the normal
  profile; neither weakens browser security.
* Only the *active tab* of a window is exposed.

This module therefore (1) detects whether web content is exposed and says
so precisely, (2) locates the Meet captions region (aria-label "Captions",
configurable) and (3) reads that subtree with a single cached UIA call per
tick instead of walking element by element.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Sequence

from app.capture.base import CaptionSource, CaptureResult, CaptureUnavailable
from app.capture.caption_buffer import CaptionBlock, normalize_text, split_inline_speaker

log = logging.getLogger(__name__)

# UIA constants
UIA_NamePropertyId = 30005
UIA_ControlTypePropertyId = 30003
UIA_ClassNamePropertyId = 30012
UIA_BoundingRectanglePropertyId = 30001
UIA_LocalizedControlTypePropertyId = 30004
TreeScope_Element = 1
TreeScope_Children = 2
TreeScope_Descendants = 4
TreeScope_Subtree = 7
CT_Button = 50000
CT_Image = 50006
CT_Text = 50020
CT_Document = 50030
CT_Group = 50026
CT_Pane = 50033
CT_Custom = 50025
UIA_TextPatternId = 10014
# On-screen lines read per change: enough for the largest "last N lines" setting plus name rows.
SCREEN_LINE_ROWS = 24
# Controls that never appear inside live captions but do appear in look-alikes such as
# Meet's Settings > Captions tab ("Font color", "Background color", "Reset").
FORM_CONTROL_TYPES = {
    50002,  # CheckBox
    50003,  # ComboBox
    50004,  # Edit
    50007,  # ListItem
    50008,  # List
    50011,  # MenuItem
    50013,  # RadioButton
    50015,  # Slider
    50018,  # Tab
    50019,  # TabItem
}


@dataclass
class AxNode:
    """Lightweight snapshot of a UIA element (pure data, testable)."""
    control_type: int
    name: str = ""
    class_name: str = ""
    children: list["AxNode"] = field(default_factory=list)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


# ---------------------------------------------------------------- parsing
def is_live_caption_tree(tree: "AxNode") -> bool:
    """False for settings panels/dialogs that share the caption region's name."""
    return not any(n.control_type in FORM_CONTROL_TYPES for n in tree.walk())


def _looks_like_speaker(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > 40:
        return False
    if t[-1] in ".?!,;:。？！、，：；…":
        return False
    words = t.split()
    if len(words) > 4:
        return False
    # Names are capitalized ("Sarah Miller"); CJK names (田中, ヤマダ) have no capital letters.
    return all(w[:1].isupper() or not w[:1].isalpha() or _CJK_NAME_RE.match(w) for w in words) \
        or t.casefold() == "you"


# Kanji, katakana or Hangul first character (hiragana-only words such as "はい" are not names).
_CJK_NAME_RE = re.compile(r"[一-鿿゠-ヿ가-힣]")


def _leaf_texts(node: AxNode, ignore: set[str]) -> list[tuple[int, str]]:
    """(control_type, text) for text-bearing leaves, document order, buttons skipped."""
    out: list[tuple[int, str]] = []

    def rec(n: AxNode) -> None:
        if n.control_type == CT_Button:
            return
        if not n.children:
            t = normalize_text(n.name)
            if t and t.casefold() not in ignore:
                out.append((n.control_type, t))
            return
        # Chrome sometimes names a container with the concatenated text of its children;
        # prefer the children to keep speaker and text apart.
        for c in n.children:
            rec(c)

    rec(node)
    deduped: list[tuple[int, str]] = []
    for item in out:
        if not deduped or deduped[-1][1] != item[1]:
            deduped.append(item)
    return deduped


def _is_name_text_block(node: AxNode) -> bool:
    """[group with one short name leaf, group with caption text] - the real Meet layout."""
    kids = [c for c in node.children if c.control_type != CT_Button]
    if len(kids) != 2 or not kids[0].children or not kids[1].children:
        return False
    names = [n for n in kids[0].walk() if not n.children and normalize_text(n.name)]
    texts = [n for n in kids[1].walk() if not n.children and normalize_text(n.name)]
    return len(names) == 1 and _looks_like_speaker(names[0].name) and bool(texts)


def parse_caption_region(
    region: AxNode,
    ignore_strings: Sequence[str] = (),
    known_speakers: Sequence[str] = (),
) -> list[CaptionBlock]:
    """Turn the Meet captions region subtree into caption blocks (oldest first).

    Chrome flattens the DOM: the per-block ``div`` usually disappears from the
    accessibility tree, leaving a flat sequence of groups such as
    ``[name: "Jane"] [text: "Can you..."] [name: "You"] [text: "Sure..."]``
    (verified against a Meet-like page in real Chrome). So blocks are rebuilt
    sequentially: a short name-like leaf that is followed by caption text
    starts a new block.
    """
    ignore = {s.casefold() for s in ignore_strings}
    known = {s.casefold() for s in known_speakers if s}
    node = region
    while True:  # skip wrapper divs (ignoring buttons such as "Jump to bottom")
        kids = [c for c in node.children if c.control_type != CT_Button]
        if len(kids) == 1 and kids[0].children:
            node = kids[0]
            continue
        break
    containers = [c for c in node.children if c.control_type != CT_Button] or [node]
    # Real Meet blocks are [name part, text part]. When such blocks exist, anything else in the
    # region (e.g. the caption-language badge that produced "@ English You") is not a caption.
    structured = [c for c in containers if _is_name_text_block(c)]
    if structured:
        containers = structured

    # (container index, control type, text)
    leaves: list[tuple[int, int, str]] = []
    for ci, container in enumerate(containers):
        for ct, text in _leaf_texts(container, ignore):
            leaves.append((ci, ct, text))

    blocks: list[CaptionBlock] = []
    speaker: str | None = None
    parts: list[str] = []

    def flush() -> None:
        body = normalize_text(" ".join(parts))
        if body:
            spk, body = (speaker, body) if speaker else split_inline_speaker(body)
            blocks.append(CaptionBlock(text=body, speaker=spk))

    for i, (ci, ct, text) in enumerate(leaves):
        nxt = leaves[i + 1] if i + 1 < len(leaves) else None
        alone_in_container = (sum(1 for c, _, _ in leaves if c == ci) == 1)
        first_in_container = i == 0 or leaves[i - 1][0] != ci
        candidate = (text.casefold() in known) or (
            _looks_like_speaker(text) and (alone_in_container or first_in_container))
        is_speaker = candidate and nxt is not None
        if ct == CT_Image:
            # avatar alt text: use as speaker only when no explicit name follows
            if candidate and nxt is not None and not _looks_like_speaker(nxt[2]):
                flush()
                speaker, parts = text, []
            continue
        if is_speaker and nxt is not None and nxt[1] != CT_Image:
            flush()
            speaker, parts = text, []
            continue
        parts.append(text)
    flush()
    return blocks


# ------------------------------------------------------------- UIA access
class AccessibilityCaptionSource(CaptionSource):
    method_name = "Windows Accessibility"

    def __init__(
        self,
        hwnd_provider: Callable[[], int],
        region_names: Sequence[str] = ("Captions",),
        ignore_strings: Sequence[str] = (),
        refind_interval_s: float = 1.5,
        class_hints: Sequence[str] = ("live-transcription-subtitle",),
    ):
        self._hwnd_provider = hwnd_provider
        self._region_names = [n for n in region_names if n] or ["Captions"]
        self._class_hints = [h.lower() for h in class_hints if h]
        # The region's own label (e.g. Meet's "Captions") can appear as text inside it.
        self._ignore = list(ignore_strings) + self._region_names
        self._refind_interval = refind_interval_s
        self._uia = None
        self._cache_req = None
        self._region = None
        self._region_hwnd = 0
        self._last_find = 0.0
        self.web_content_exposed: bool | None = None
        self.last_find_ms: float | None = None
        self.known_speakers: list[str] = []
        self._doc = None
        self._text_pattern = None
        self._lines_key: tuple | None = None
        self._screen_lines: list | None = None

    def open(self) -> None:
        try:
            import uiautomation as auto  # noqa: F401  (initialises comtypes UIA bindings)
            from uiautomation.uiautomation import _AutomationClient
        except Exception as exc:
            raise CaptureUnavailable(f"uiautomation not available: {exc}") from exc
        self._uia = _AutomationClient.instance().IUIAutomation
        cr = self._uia.CreateCacheRequest()
        for pid in (UIA_NamePropertyId, UIA_ControlTypePropertyId, UIA_ClassNamePropertyId):
            cr.AddProperty(pid)
        cr.TreeScope = TreeScope_Subtree
        cr.TreeFilter = self._uia.CreateTrueCondition()
        self._cache_req = cr
        # For scanning a whole page once: class name only, no subtree
        scan = self._uia.CreateCacheRequest()
        scan.AddProperty(UIA_ClassNamePropertyId)
        scan.TreeScope = TreeScope_Subtree
        scan.TreeFilter = self._uia.CreateTrueCondition()  # raw view: plain <div>s are not "controls"
        self._scan_req = scan

    def close(self) -> None:
        self._region = None
        self._uia = None
        self._cache_req = None

    # -- helpers ---------------------------------------------------------
    def _root(self, hwnd: int):
        return self._uia.ElementFromHandle(hwnd)

    def _document(self, hwnd: int):
        """UIA element of the active tab's web document, or None.

        Two layouts exist (both seen on real Chrome): the page hangs under a
        "Chrome Legacy Window" child HWND, or - with no such HWND - directly
        under the browser's WebView node in the main window's tree.
        """
        from app.capture.chrome_detector import find_render_widget
        rw_hwnd = find_render_widget(hwnd)
        if rw_hwnd:
            rw = self._root(rw_hwnd)
            # Raw view: FindFirst(Children) skips the Document node (it is not in the
            # control view) and returns its first child instead - verified in testing.
            doc = self._uia.RawViewWalker.GetFirstChildElement(rw)
            if doc and self._has_content(doc):
                return doc
        return self._find_web_document(self._root(hwnd))

    def _has_content(self, doc) -> bool:
        r = doc.CurrentBoundingRectangle
        return (r.right - r.left) > 0 and (r.bottom - r.top) > 0 and bool(
            self._uia.RawViewWalker.GetFirstChildElement(doc))

    def _find_web_document(self, root, max_depth: int = 14):
        """Breadth-first search of the browser UI for the visible page Document.

        Browser-UI Documents (WebView, ContentsWebView...) have a class name;
        the page Document has none and is named after the page title.
        """
        walker = self._uia.RawViewWalker
        level = [root]
        for _ in range(max_depth):
            nxt = []
            for el in level:
                child = walker.GetFirstChildElement(el)
                while child:
                    if (child.CurrentControlType == CT_Document and not child.CurrentClassName
                            and child.CurrentName and self._has_content(child)):
                        return child
                    nxt.append(child)
                    child = walker.GetNextSiblingElement(child)
            if not nxt:
                break
            level = nxt
        return None

    def _name_condition(self):
        conds = [self._uia.CreatePropertyCondition(UIA_NamePropertyId, n) for n in self._region_names]
        if len(conds) == 1:
            return conds[0]
        cond = conds[0]
        for c in conds[1:]:
            cond = self._uia.CreateOrCondition(cond, c)
        return cond

    def check_web_content(self, hwnd: int) -> bool:
        """True if Chrome exposes web page content (renderer accessibility on)."""
        doc = self._document(hwnd)
        if doc is None:
            return False
        r = doc.CurrentBoundingRectangle
        has_size = (r.right - r.left) > 0 and (r.bottom - r.top) > 0
        child = self._uia.RawViewWalker.GetFirstChildElement(doc)
        return bool(has_size and child)

    def _find_region(self, hwnd: int):
        """Caption container: by accessible name (Meet: aria-label "Captions"),
        else by HTML class hint (Zoom web client: "live-transcription-subtitle…";
        Chrome exposes the HTML class attribute as the UIA ClassName)."""
        t = time.perf_counter()
        doc = self._document(hwnd)
        self._doc, self._text_pattern, self._lines_key = doc, None, None
        region = None
        if doc is not None:
            region = self._first_live_region(doc)
            if region is None and self._class_hints and self._is_zoom(hwnd):
                region = self._find_by_class_hint(doc)
        self.last_find_ms = (time.perf_counter() - t) * 1000
        return region

    def _first_live_region(self, doc):
        """First element with a caption-region name that really holds live captions.

        Meet's Settings > Captions tab has the same name; real calls showed it being
        picked (its "Font color / Background color / Reset" text was sent as a question).
        """
        arr = doc.FindAll(TreeScope_Descendants, self._name_condition())
        if not arr:
            return None
        for i in range(arr.Length):
            el = arr.GetElement(i)
            try:
                if is_live_caption_tree(self._snapshot(el)):
                    return el
            except Exception:
                continue
        return None

    @staticmethod
    def _is_zoom(hwnd: int) -> bool:
        from app.capture.chrome_detector import get_window_title, meeting_platform
        return meeting_platform(get_window_title(hwnd)) == "zoom"

    def _find_by_class_hint(self, doc):
        # FindAll skips plain containers (not in the control view), so cache the raw
        # subtree's class names in one cross-process call and search it here.
        root = doc.BuildUpdatedCache(self._scan_req)
        stack = [root]
        while stack:  # depth-first, document order: the outermost matching container wins
            el = stack.pop()
            cls = (el.CachedClassName or "").lower()
            if cls and any(h in cls for h in self._class_hints):
                return el
            kids = el.GetCachedChildren()
            if kids:
                stack.extend(kids.GetElement(i) for i in range(kids.Length - 1, -1, -1))
        return None

    def _snapshot(self, element) -> AxNode:
        cached = element.BuildUpdatedCache(self._cache_req)

        def conv(el, depth=0) -> AxNode:
            node = AxNode(el.CachedControlType, el.CachedName or "", el.CachedClassName or "")
            if depth > 30:
                return node
            kids = el.GetCachedChildren()
            if kids:
                for i in range(kids.Length):
                    node.children.append(conv(kids.GetElement(i), depth + 1))
            return node

        return conv(cached)

    # -- main entry --------------------------------------------------------
    def read(self) -> CaptureResult:
        t0 = time.perf_counter()
        hwnd = self._hwnd_provider()
        if not hwnd:
            return CaptureResult(message="No Chrome meeting window selected")
        if self._uia is None:
            self.open()
        if hwnd != self._region_hwnd:
            self._region = None
            self._region_hwnd = hwnd
            self.web_content_exposed = None
        if self._region is None:
            now = time.monotonic()
            if now - self._last_find < self._refind_interval:
                return CaptureResult(source_ok=bool(self.web_content_exposed),
                                     message=self._not_found_message(),
                                     capture_ms=(time.perf_counter() - t0) * 1000)
            self._last_find = now
            try:
                self.web_content_exposed = self.check_web_content(hwnd)
                if not self.web_content_exposed:
                    return CaptureResult(message=self._not_found_message(),
                                         capture_ms=(time.perf_counter() - t0) * 1000)
                self._region = self._find_region(hwnd)
            except Exception as exc:
                log.debug("UIA find failed: %s", exc)
                self._region = None
            if self._region is None:
                return CaptureResult(source_ok=True, message=self._not_found_message(),
                                     capture_ms=(time.perf_counter() - t0) * 1000)
            log.info("Caption region found via UIA in %.0f ms", self.last_find_ms or 0)
        try:
            tree = self._snapshot(self._region)
        except Exception as exc:  # element went stale (Meet re-rendered, reload, captions off)
            log.debug("UIA region stale: %s", type(exc).__name__)
            self._region = None
            return CaptureResult(source_ok=True, message="Caption region lost; searching again",
                                 capture_ms=(time.perf_counter() - t0) * 1000)
        if not is_live_caption_tree(tree):  # the element turned into / was replaced by a settings panel
            self._region = None
            return CaptureResult(source_ok=True, message="Found caption settings instead of live captions; "
                                                         "searching again",
                                 capture_ms=(time.perf_counter() - t0) * 1000)
        blocks = parse_caption_region(tree, self._ignore, self.known_speakers)
        key = tuple((b.speaker, b.text) for b in blocks)
        # line breaks only change with the text; a failed read (text moving) is retried
        if blocks and (key != self._lines_key or self._screen_lines is None):
            self._lines_key = key
            self._screen_lines = self._read_screen_lines(blocks)
        return CaptureResult(blocks=blocks, source_ok=True, captions_visible=True,
                             screen_lines=self._screen_lines if blocks else None,
                             message="Reading captions" if blocks else "Captions on, nobody speaking",
                             capture_ms=(time.perf_counter() - t0) * 1000)

    def _read_screen_lines(self, blocks) -> list | None:
        """(speaker, text) for each caption line as wrapped on screen, or None if Chrome
        does not report line positions (the caller then estimates them)."""
        from app.capture.screen_lines import hit_test_line_starts, label_lines
        try:
            from uiautomation.uiautomation import _AutomationClient
            core = _AutomationClient.instance().UIAutomationCore
            if self._text_pattern is None:
                if self._doc is None:
                    return None
                self._text_pattern = self._doc.GetCurrentPattern(UIA_TextPatternId).QueryInterface(
                    core.IUIAutomationTextPattern)
            tp = self._text_pattern
            found = hit_test_line_starts(tp, tp.RangeFromChild(self._region), SCREEN_LINE_ROWS)
            if found is None:
                return None
            full, starts = found
            speakers = [b.speaker for b in blocks if b.speaker] + list(self.known_speakers)
            return label_lines(full, starts, speakers)
        except Exception as exc:
            log.debug("Screen lines unavailable: %s", type(exc).__name__)
            self._text_pattern = None
            return None

    def _not_found_message(self) -> str:
        if self.web_content_exposed is False:
            return ("Chrome is not exposing page content to accessibility. Enable 'Web accessibility' "
                    "at chrome://accessibility (or start Chrome with --force-renderer-accessibility), "
                    "and keep the meeting tab active.")
        names = " / ".join(self._region_names)
        return (f"Caption area not found (looked for '{names}' and Zoom subtitles) — turn on captions "
                "in Meet/Zoom and keep the meeting tab active.")


def dump_tree(hwnd: int, path, max_depth: int = 40, max_nodes: int = 6000) -> int:
    """Diagnostic: write the UIA tree of a window to a text file. Returns node count."""
    import uiautomation as auto
    root = auto.ControlFromHandle(hwnd)
    n = 0
    with open(path, "w", encoding="utf-8") as fh:
        for ctrl, depth in auto.WalkControl(root, includeTop=True, maxDepth=max_depth):
            n += 1
            if n > max_nodes:
                fh.write("... truncated\n")
                break
            try:
                r = ctrl.BoundingRectangle
                fh.write(f"{'  ' * depth}{ctrl.ControlTypeName} name={ctrl.Name[:120]!r} "
                         f"class={ctrl.ClassName[:40]!r} lct={ctrl.LocalizedControlType!r} "
                         f"rect=({r.left},{r.top},{r.right},{r.bottom})\n")
            except Exception as exc:
                fh.write(f"{'  ' * depth}<error {type(exc).__name__}>\n")
    return n
