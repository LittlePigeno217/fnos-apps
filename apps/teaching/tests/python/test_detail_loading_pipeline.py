"""详情页加载链路回归：分段请求、缓存复用、失败降级与异步补全。"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class DetailLoadingPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ROOT / "frontend/src"
        cls.cache = _read("frontend/src/composables/detailCache.js")
        cls.detail = _read("frontend/src/components/DetailSheet.vue")
        cls.downloads = _read("frontend/src/views/DownloadsView.vue")
        cls.app = _read("frontend/src/App.vue")
        cls.api = _read("frontend/src/api.js")

    def _load_block(self) -> str:
        start = self.detail.index("async function load()")
        end = self.detail.index("/** 异步补「按番号实时搜到的 PT 种子」")
        return self.detail[start:end]

    def test_cache_dedupes_inflight_and_guards_overwrite(self):
        self.assertIn("const pending = new Map()", self.cache)
        self.assertNotIn("const pendingQuick = new Map()", self.cache)
        self.assertIn("function requestKeyOf(number, mid, withMagnets)", self.cache)
        self.assertIn("export function requestDetail(", self.cache)
        self.assertIn("export function requestDetailQuick(", self.cache)
        self.assertIn("export function prefetchDetailQuick(", self.cache)
        self.assertIn("export function prefetchDetail(", self.cache)
        self.assertIn("export function isDetailFresh(", self.cache)
        self.assertIn("if (inflight?.kind === 'full') return inflight.task", self.cache)
        self.assertIn(".detail(", self.cache)
        self.assertIn(".detailQuick(", self.cache)
        # 旧响应/quick 缓存不能覆盖更新的完整详情
        self.assertIn("if (prev.rank > rank) return false", self.cache)
        self.assertIn("if (prev.rank === rank && stamp < prev.stamp) return false", self.cache)

    def test_quick_and_full_start_concurrently_and_cache_renders_first(self):
        block = self._load_block()
        self.assertIn("const cached = getDetail(num, mid)", block)
        self.assertIn("fullPromise = requestDetail(num, mid, true)", block)
        self.assertIn("quickPromise = requestDetailQuick(num, mid, true)", block)
        # 两者都在 await 之前启动，不存在「先 await quick 再发完整请求」
        self.assertLess(block.index("fullPromise = requestDetail("), block.index("await fullPromise"))
        self.assertLess(block.index("quickPromise = requestDetailQuick("), block.index("await fullPromise"))
        self.assertNotIn("await api.detailQuick", block)
        self.assertNotIn("await api.detail(", block)
        # 刚从预热拿到的新鲜完整详情不立刻重复打 /api/detail
        self.assertIn("isDetailFresh(num, mid, FULL_REFRESH_MIN_AGE)", block)

    def test_secondary_requests_are_independent_of_full_detail(self):
        block = self._load_block()
        self.assertIn("loadPt(wantNum)", block)
        self.assertIn("loadBt(wantNum)", block)
        self.assertIn("loadLong(wantNum)", block)
        self.assertLess(block.index("loadPt(wantNum)"), block.index("await fullPromise"))
        self.assertLess(block.index("loadLong(wantNum)"), block.index("await fullPromise"))

    def test_failure_degrades_to_cache_or_keeps_error_out_of_cached_view(self):
        block = self._load_block()
        self.assertIn("let haveDetail = false", block)
        self.assertIn("if (seq !== loadSeq) return", block)
        self.assertIn("if (quickPromise) await quickPromise", block)
        self.assertIn("if (!haveDetail) error.value = e.message || '详情加载失败'", block)
        # quick 失败静默，不影响完整详情
        self.assertIn(".catch(() => {", block)
        # PT/BT 失败不抛错
        pt_block = self.detail[self.detail.index("async function loadPt(num)"):self.detail.index("/** 异步补外部 BT 源")]
        self.assertIn("ptSearched.value = []", pt_block)
        self.assertIn("if (seq !== ptReqSeq) return", pt_block)
        bt_block = self.detail[self.detail.index("async function loadBt(num)"):self.detail.index("/** 是否已有任意可展示的下载链接")]
        self.assertIn("BT 源暂时搜不到", bt_block)
        self.assertIn("if (seq !== btReqSeq) return", bt_block)

    def test_title_translation_is_async_and_original_title_remains_readable(self):
        self.assertIn("function scheduleAutoTranslate()", self.detail)
        self.assertIn("void maybeAutoTranslate()", self.detail)
        sched = self.detail[
            self.detail.index("function scheduleAutoTranslate()"):self.detail.index("async function maybeAutoTranslate()")
        ]
        self.assertIn("setTimeout(() => {", sched)
        self.assertNotIn("await", sched)
        self.assertIn("formattedZh.value || formattedCachedZh.value || title.value", self.detail)
        block = self._load_block()
        self.assertNotIn("await maybeAutoTranslate", block)
        self.assertNotIn("await doTranslate", block)

    def test_media_library_probe_is_deferred(self):
        self.assertIn("function scheduleLibraryProbe(num)", self.detail)
        probe = self.detail[
            self.detail.index("function scheduleLibraryProbe(num)"):self.detail.index("function resLabel(r)")
        ]
        self.assertIn("setTimeout(() => {", probe)
        self.assertIn("ensureNumbers([num])", probe)
        self.assertIn("loadLibraryConfig()", probe)
        watcher = self.detail[
            self.detail.index("watch(\n  () => [props.modelValue, number.value]"):self.detail.index("function resLabel(r)")
        ]
        self.assertIn("scheduleLibraryProbe(num)", watcher)
        self.assertNotIn("ensureNumbers([num])", watcher)

    def test_downloads_prefetch_coordinates_with_detail_cache(self):
        self.assertIn("prefetchDetailQuick", self.downloads)
        self.assertIn("prefetchDetail as prefetchDetailRequest", self.downloads)
        self.assertIn("prefetchDetailQuick(num, '')", self.downloads)
        self.assertIn("prefetchDetailRequest(num, '', true)", self.downloads)
        self.assertNotIn("api.detail(", self.downloads)
        warm = self.downloads[
            self.downloads.index("function warmVisibleCards()"):self.downloads.index("async function load(")
        ]
        self.assertIn("startQuickWarm", warm)
        self.assertNotIn("startPrefetch(", warm)
        open_fn = self.downloads[
            self.downloads.index("function openDetail(it)"):self.downloads.index("function showSpeed(it)")
        ]
        self.assertIn("id: ''", open_fn)

    def test_seed_cover_falls_back_to_thumb(self):
        self.assertIn("props.seed?.cover || props.seed?.thumb", self.detail)
        self.assertIn("else if (m.thumb) seed.cover = m.thumb", self.app)

    def test_secondary_endpoints_stay_independent(self):
        self.assertIn("detailPt: (number) => req('/detail/pt'", self.api)
        self.assertIn("detailBt: (number) => req('/detail/bt'", self.api)
        self.assertIn("longImage: (number, force = false)", self.api)
        self.assertIn("api.detailPt(num)", self.detail)
        self.assertIn("api.detailBt(num)", self.detail)
        self.assertIn("api.longImage(num, force)", self.detail)


if __name__ == "__main__":
    unittest.main()
