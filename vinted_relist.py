#!/usr/bin/env python3
"""
vinted_relist.py
自動備份並重新上架 vinted.co.uk 的所有商品。

Phase 1 — 備份：抓取所有商品資料（含 Category/Brand/Size/Condition）+ 下載圖片
Phase 2 — 刪除：逐一刪除原本的商品
Phase 3 — 重新上架：Bookmarklet 自動填入所有欄位 + PyAutoGUI 自動點擊書籤
"""

import asyncio
import json
import random
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from playwright.async_api import async_playwright, Page

# ── 設定 ──────────────────────────────────────────────────────────────────────
with open("config.json", encoding="utf-8") as _f:
    _cfg = json.load(_f)

EMAIL    = _cfg["email"]
PASSWORD = _cfg["password"]
BASE     = "https://www.vinted.co.uk"
BACKUP   = Path("backup")
HEADLESS = False
SERVER_PORT = 8765
CATEGORY_CONFIG_FILE = Path("category_config.json")
KEEP_VERSIONS = 2   # 備份保留幾版（最新 + 上一版），更舊的自動刪除
_VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ── 備份版本管理 ──────────────────────────────────────────────────────────────
# 結構：backup/<YYYY-MM-DD>/<item_id>/{data.json, photo_N.jpg}
def _backup_versions() -> list[Path]:
    """backup/ 底下的版本資料夾，由舊到新排序。"""
    if not BACKUP.exists():
        return []
    return sorted(d for d in BACKUP.iterdir() if d.is_dir() and _VERSION_RE.match(d.name))


def _latest_version() -> Path | None:
    vers = _backup_versions()
    return vers[-1] if vers else None


def _migrate_flat_backup() -> None:
    """舊格式 backup/<item_id>/ → backup/<資料夾日期>/<item_id>/"""
    if not BACKUP.exists():
        return
    flat = [d for d in BACKUP.iterdir() if d.is_dir() and d.name.isdigit()]
    if not flat:
        return
    for d in flat:
        ver = time.strftime("%Y-%m-%d", time.localtime(d.stat().st_mtime))
        (BACKUP / ver).mkdir(exist_ok=True)
        try:
            d.rename(BACKUP / ver / d.name)
        except OSError as e:
            print(f"  ⚠️  無法搬移舊備份 {d.name}（{e}），保留原位，請手動處理")
    print(f"  ✓ 已將 {len(flat)} 個舊備份依日期整理成版本：{[v.name for v in _backup_versions()]}")


def _fix_photos(data: dict, item_dir: Path) -> dict:
    """照片路徑以實際資料夾為準（舊 data.json 裡的路徑可能已失效）。"""
    photos = sorted(item_dir.glob("photo_*.jpg"), key=lambda x: int(x.stem.split("_")[1]))
    data["local_photos"] = [str(x) for x in photos]
    return data


def _load_items(ver: Path | None) -> list[dict]:
    """讀取某版備份的所有商品，照片路徑以實際資料夾為準。"""
    if not ver:
        return []
    items = []
    for f in sorted(ver.glob("*/data.json")):
        items.append(_fix_photos(json.loads(f.read_text()), f.parent))
    return items


def _prune_versions() -> None:
    """只保留最新 KEEP_VERSIONS 版；刪除更舊的版本前先列出並確認。"""
    vers = _backup_versions()
    old_vers = vers[:-KEEP_VERSIONS]
    if not old_vers:
        return
    print("\n  備份版本：")
    for v in vers:
        n = len(list(v.glob("*/data.json")))
        mark = "  ← 將刪除" if v in old_vers else ""
        print(f"    {v.name}：{n} 件{mark}")
    print("  （若最新版件數明顯偏少，例如上次刪除後還沒重新上架，請選 n 保留舊版）")
    if not confirm(f"  刪除最舊的 {len(old_vers)} 個版本？"):
        print("  保留所有版本")
        return
    for old in old_vers:
        shutil.rmtree(old)
        print(f"  🗑  已刪除：{old.name}")


def jitter(lo=3.0, hi=7.0) -> float:
    return random.uniform(lo, hi)


def confirm(prompt: str) -> bool:
    ans = input(f"\n{prompt} [y/n]: ").strip().lower()
    return ans in ("y", "yes", "")


COOKIE_FILE = Path("cookies.json")


async def save_cookies(page: Page) -> None:
    cookies = await page.context.cookies()
    COOKIE_FILE.write_text(json.dumps(cookies, ensure_ascii=False, indent=2))
    print("  ✓ Cookie 已儲存")


async def load_cookies(page: Page) -> bool:
    if not COOKIE_FILE.exists():
        return False
    cookies = json.loads(COOKIE_FILE.read_text())
    await page.context.add_cookies(cookies)
    return True


# ── 登入 ─────────────────────────────────────────────────────────────────────
async def login(page: Page) -> None:
    print("→ 開啟 Vinted…")
    if await load_cookies(page):
        await page.goto(BASE, wait_until="domcontentloaded")
        await asyncio.sleep(2)
        if not await page.locator('a[href*="signup"], a[href*="login"]').count():
            print("  ✓ 自動登入成功")
            return
        print("  Cookie 已過期，需要重新登入")
    await page.goto(
        "https://www.vinted.co.uk/member/signup/select_type?ref_url=%2F",
        wait_until="domcontentloaded"
    )
    print("  請在瀏覽器手動登入後按 Enter")
    input("  → 登入完成：")
    await page.wait_for_load_state("networkidle")
    await save_cookies(page)
    print("  ✓ 登入成功")


# ── 收集商品 URL ───────────────────────────────────────────────────────────────
async def collect_urls(page: Page) -> list[str]:
    print("→ 請前往你的 Wardrobe 後按 Enter")
    input("  → 按 Enter：")
    prev = 0
    for _ in range(30):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(1.5)
        links = await page.eval_on_selector_all('a[href*="/items/"]', "els => els.map(e => e.href)")
        if len(links) == prev:
            break
        prev = len(links)
    urls = sorted({
        l for l in links
        if l.split("?")[0].rstrip("/").split("/")[-1].isdigit()
    })
    print(f"  找到 {len(urls)} 件商品")
    return urls


# ── 只收集商品 URL（不備份）────────────────────────────────────────────────────
async def collect_urls_only(page: Page) -> list[str]:
    """僅收集 Wardrobe 中未售出/未保留的商品 URL，不抓取文案/不下載圖片/不備份。
    
    會自動比對 backup/ 資料夾，區分：
      - 「已有備份」：backup/ 下有對應資料夾的商品
      - 「新上架」：backup/ 下沒有對應資料夾的商品（從未備份過）
    """
    print("→ 請前往你的 Wardrobe 後按 Enter")
    input("  → 按 Enter：")
    prev = 0
    for _ in range(30):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(1.5)
        links = await page.eval_on_selector_all('a[href*="/items/"]', "els => els.map(e => e.href)")
        if len(links) == prev:
            break
        prev = len(links)

    # 從 Wardrobe 頁面過濾掉已售出 / Reserved 的商品
    sold_reserved_urls = set()
    sold_reserved_urls_raw = await page.evaluate("""() => {
        var results = [];
        var cards = document.querySelectorAll('a[href*="/items/"]');
        cards.forEach(function(card) {
            var allEls = card.querySelectorAll('div, span, p');
            for (var i = 0; i < allEls.length; i++) {
                var el = allEls[i];
                var txt = el.textContent.trim();
                if (el.children.length <= 2 && (txt === 'Sold' || txt === 'Reserved' || txt === 'Réservé' || txt === 'Vendu')) {
                    results.push(card.href);
                    return;
                }
            }
        });
        return results;
    }""")
    sold_reserved_urls = set(sold_reserved_urls_raw)

    urls = sorted({
        l for l in links
        if l.split("?")[0].rstrip("/").split("/")[-1].isdigit()
        and l not in sold_reserved_urls
    })
    skipped = len(sold_reserved_urls)
    print(f"  找到 {len(urls)} 件商品（跳過 {skipped} 件已售出/Reserved）")

    # ── 比對 backup/ 資料夾，區分已有備份 vs 新上架 ─────────────────────────
    latest = _latest_version()
    existing_ids = {f.parent.name for f in latest.glob("*/data.json")} if latest else set()
    backup_items = []   # 已有備份
    new_items = []      # 新上架（從未備份過）

    for url in urls:
        item_id = url.rstrip("/").split("/")[-1]
        if item_id in existing_ids:
            backup_items.append((item_id, url))
        else:
            new_items.append((item_id, url))

    print()
    print(f"  ── Wardrobe 商品分類 ─────────────────────────")
    if backup_items:
        print(f"  已有備份：{len(backup_items)} 件")
        for idx, (item_id, url) in enumerate(backup_items, 1):
            data_file = latest / item_id / "data.json"
            title = item_id
            if data_file.exists():
                try:
                    title = json.loads(data_file.read_text()).get("title", item_id)
                except Exception:
                    pass
            print(f"    {idx}. [{item_id}] {title[:40]}")
    if new_items:
        print(f"  新上架（未備份）：{len(new_items)} 件")
        for idx, (item_id, url) in enumerate(new_items, 1):
            print(f"    {idx}. [{item_id}] {url}")
    print(f"  ──────────────────────────────────────────────")
    print(f"  合計：{len(urls)} 件（已有備份 {len(backup_items)} / 新上架 {len(new_items)}）")
    print()

    return urls


# ── 抓取單一商品（含 Category/Brand/Size/Condition）──────────────────────────
def _clean_attr(value: str, label: str) -> str:
    """丟掉誤抓到的 UI 標籤文字（例如 "Brand menu"、"Condition"）。"""
    v = (value or "").strip()
    return "" if v.lower() in (label, f"{label} menu", "") else v


async def scrape_item(page: Page, url: str) -> dict | None:
    for attempt in range(3):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            break
        except Exception:
            if attempt == 2:
                print(f"  ✗ 頁面載入失敗，略過")
                return None
            await asyncio.sleep(5)
    await asyncio.sleep(jitter(2, 4))

    for sel in ['[data-testid="item-status--sold"]', 'text="Sold"', '[class*="sold"]', 'text="Reserved"']:
        if await page.locator(sel).count():
            print("  ↷ 已售出，略過")
            return None

    try:
        title = await page.locator("h1").first.inner_text()

        # 先嘗試展開描述（點擊 Show more 按鈕）
        for expand_sel in [
            '[data-testid="item-description-show-more"]',
            'button:has-text("Show more")',
            'button:has-text("more")',
            '[class*="description"] button',
            'text="and more"',
        ]:
            expand_btn = page.locator(expand_sel)
            if await expand_btn.count():
                try:
                    await expand_btn.first.click()
                    await asyncio.sleep(0.5)
                except Exception:
                    pass
                break

        desc_loc = page.locator('[itemprop="description"]')
        description = await desc_loc.inner_text() if await desc_loc.count() else ""

        # 清理描述文字：移除 Vinted UI 殘留文字（"...and more", "Show less" 等）
        _cleanup_patterns = [
            "\n…and more", "\n...and more", "\nand more",
            "\n…more", "\n...more",
            "\nShow less", "\nShow more",
            "\nAfficher moins", "\nVoir plus",
            "\nVer más", "\nMostrar menos",
            "\nMehr anzeigen", "\nWeniger anzeigen",
            "\nPiù", "\nMostra meno",
        ]
        for _pat in _cleanup_patterns:
            if description.endswith(_pat):
                description = description[:-len(_pat)].rstrip()
        # 也處理 "…and more\n" 在末尾（帶換行）
        description = re.sub(r'\n{0,2}[\u2026\.]{1,3}\s*and more\s*$', '', description).rstrip()
        description = re.sub(r'\n{0,2}Show (?:more|less)\s*$', '', description).rstrip()

        # 偵測「Show more」沒展開造成的截斷（例如結尾是 "... more"）
        truncated = bool(re.search(r'(?:\u2026|\.\.\.)\s*more\s*$', description))
        if truncated:
            description = re.sub(r'\s*(?:\u2026|\.\.\.)\s*more\s*$', '', description).rstrip()
            print("\n    ⚠️  描述被截斷（Show more 沒展開），上架前請補全", end=" ")
        description = description.replace("\u200b", "")  # 移除零寬字元

        price_loc = page.locator('[data-testid="item-price"]')
        price = await price_loc.inner_text() if await price_loc.count() else ""

        photos: list[str] = await page.eval_on_selector_all(
            '[data-testid="item-photo"] img, .item-photos img, [class*="photo"] img',
            "els => [...new Set(els.map(e => e.src))].filter(s => s.startsWith('http'))"
        )

        # 抓取 Category / Brand / Size / Condition
        attrs = await page.evaluate("""() => {
            var r = {category:'', brand:'', size:'', condition:'', material:''};

            // Category from breadcrumbs
            var bc = [...document.querySelectorAll(
                'nav[aria-label*="breadcrumb" i] a, [class*="breadcrumb" i] a, [data-testid*="breadcrumb"] a'
            )];
            if (bc.length > 1) {
                var parts = bc.slice(1, -1).map(a => a.textContent.trim()).filter(Boolean);
                r.category = parts.join(' > ');
            }

            // Attribute blocks
            var attrSels = [
                '[class*="ItemAttribute"]', '[class*="item-attribute"]',
                '[data-testid*="attribute"]', '[class*="details"] [class*="row"]',
                '[class*="details-list"] li'
            ];
            attrSels.forEach(function(sel) {
                document.querySelectorAll(sel).forEach(function(el) {
                    var txt = el.textContent.trim().toLowerCase();
                    var val = el.querySelector(
                        '[class*="value"], [class*="body"], h3, strong, p:last-child, span:last-child'
                    );
                    var valTxt = val ? val.textContent.trim() : '';
                    if (!valTxt) return;
                    if (!r.brand && txt.includes('brand')) r.brand = valTxt;
                    if (!r.size && txt.includes('size')) r.size = valTxt;
                    if (!r.condition && txt.includes('condition')) r.condition = valTxt;
                    if (!r.material && txt.includes('material')) r.material = valTxt;
                });
            });

            // Fallback: dt/dd pairs
            if (!r.brand || !r.size || !r.condition || !r.material) {
                document.querySelectorAll('dt').forEach(function(dt) {
                    var key = dt.textContent.trim().toLowerCase().replace(':', '');
                    var dd = dt.nextElementSibling;
                    var v = dd ? dd.textContent.trim() : '';
                    if (!r.brand && key === 'brand') r.brand = v;
                    if (!r.size && key === 'size') r.size = v;
                    if (!r.condition && (key === 'condition' || key === 'item condition')) r.condition = v;
                    if (!r.material && key === 'material') r.material = v;
                });
            }

            return r;
        }""")

        return {
            "url": url,
            "title": title.strip(),
            "description": description.strip(),
            "price": price.strip(),
            "truncated": truncated,
            "photos": photos,
            "category":  attrs.get("category", ""),
            "brand":     _clean_attr(attrs.get("brand", ""), "brand"),
            "size":      attrs.get("size", ""),
            "condition": _clean_attr(attrs.get("condition", ""), "condition"),
            "material":  attrs.get("material", ""),
        }
    except Exception as e:
        print(f"  ✗ 抓取失敗 {url}: {e}")
        return None


# ── Phase 1：備份 ─────────────────────────────────────────────────────────────
async def phase_backup(page: Page, urls: list[str]) -> list[dict]:
    ver_dir = BACKUP / time.strftime("%Y-%m-%d")
    ver_dir.mkdir(parents=True, exist_ok=True)
    print(f"  備份版本：{ver_dir}")
    items = []
    for i, url in enumerate(urls, 1):
        item_id = url.rstrip("/").split("/")[-1]
        item_dir = ver_dir / item_id
        json_file = item_dir / "data.json"

        if json_file.exists():
            print(f"  [{i}/{len(urls)}] 已備份，跳過：{item_id}")
            items.append(_fix_photos(json.loads(json_file.read_text()), item_dir))
            continue

        print(f"  [{i}/{len(urls)}] 抓取 {item_id}…", end=" ", flush=True)
        data = await scrape_item(page, url)
        if not data:
            continue
        item_dir.mkdir(exist_ok=True)

        local_photos: list[str] = []
        for j, src in enumerate(data["photos"]):
            dest = item_dir / f"photo_{j}.jpg"
            try:
                urllib.request.urlretrieve(src, dest)
                local_photos.append(str(dest))
            except Exception as e:
                print(f"\n    圖片 {j} 下載失敗：{e}")
        data["local_photos"] = local_photos
        json_file.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        items.append(data)
        brand_info = f"Brand:{data.get('brand','?')}" if data.get('brand') else ""
        cat_info   = data.get('category', '')[:25] or "no-cat"
        print(f"✓  ({len(local_photos)} 張圖  {brand_info}  {cat_info})")
        await asyncio.sleep(jitter())
    if items:
        _prune_versions()
    return items


# ── Phase 2：刪除 ─────────────────────────────────────────────────────────────
async def delete_item(page: Page, url: str) -> None:
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        await asyncio.sleep(jitter(2, 4))

        # 檢查頁面是否為 404（商品已不存在）
        title = await page.title()
        page_url = page.url
        if "404" in title or "/404" in page_url or "could not be found" in title.lower():
            print("    ✓ 商品已不存在（404），自動跳過")
            return

        # 檢查是否已售出 / Reserved — 已售出的商品無法刪除，跳過
        is_sold = await page.evaluate("""() => {
            // 遍歷所有元素，找純文字的 "Sold" / "Reserved" badge
            var allEls = document.querySelectorAll('div, span, p');
            for (var i = 0; i < allEls.length; i++) {
                var el = allEls[i];
                var txt = el.textContent.trim().toLowerCase();
                // 只檢查葉節點或幾乎無子元素的元素
                if (el.children.length <= 2) {
                    if (txt === 'sold' || txt === 'reserved' || txt === 'item sold' || txt === 'sold out'
                        || txt === 'vendu' || txt === 'réservé') {
                        return txt;
                    }
                }
            }
            return '';
        }""")
        if is_sold:
            print(f"    ✓ 已售出/Reserved（{is_sold}），跳過不刪除")
            return

        # 第二道保險（白名單）：只有看得到「在架中」才有的按鈕（Bump / Mark as reserved）才刪除。
        # Sold 的商品沒有這些按鈕 → 一律跳過，保護成交紀錄。認不出來時寧可不刪。
        is_active = await page.evaluate("""() => {
            var keys = ['bump', 'mark as reserved', 'remonter', 'marquer comme réservé'];
            return [...document.querySelectorAll('button, a, [role="button"]')].some(function(b) {
                var t = b.textContent.trim().toLowerCase();
                return t.length < 40 && keys.some(function(k) { return t.indexOf(k) !== -1; });
            });
        }""")
        if not is_active:
            print("    🛡  找不到 Bump / Mark as reserved 按鈕，無法確認在架中，程式不會自動刪除")
            print(f"       請到瀏覽器看這件：{url}")
            print("       • 如果是 Sold → 直接按 Enter 跳過（保留成交紀錄）")
            print("       • 如果還在架 → 請手動刪除後再按 Enter（否則重新上架會重複）")
            input("    → 按 Enter 繼續：")
            return

        for sel in ['[data-testid="item-more-options"]', 'button[aria-label*="more" i]',
                    'button[aria-label*="options" i]', '[data-testid="item-actions"] button']:
            btn = page.locator(sel)
            if await btn.count():
                await btn.first.click()
                await asyncio.sleep(1.5)
                break
        for sel in ['[data-testid="delete-item"]', 'button:has-text("Delete")', 'a:has-text("Delete")']:
            btn = page.locator(sel)
            if await btn.count():
                await btn.first.click()
                await asyncio.sleep(1.5)
                break
        await asyncio.sleep(2)
        for sel in ['button:has-text("Confirm")', '[data-testid="confirm-delete"]',
                    '[role="dialog"] button:has-text("Delete")', '[role="dialog"] button:has-text("Confirm")']:
            btn = page.locator(sel)
            if await btn.count():
                await btn.first.click()
                await asyncio.sleep(3)
                print("    ✓ 已刪除")
                return
    except Exception as e:
        print(f"    ✗ 自動刪除失敗：{e}")
    print(f"    ⚠️  請手動刪除：{url}")
    input("    → 刪除後按 Enter：")


# ── HTTP Server ───────────────────────────────────────────────────────────────
_current_item: dict | None = None


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/current":
            self._json(_current_item)
        elif path.startswith("/photo/"):
            try:
                idx = int(path.split("/")[-1])
                photos = (_current_item or {}).get("local_photos", [])
                photo_path = Path(photos[idx])
                if photo_path.exists():
                    data = photo_path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
            except Exception:
                pass
            self.send_response(404)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def _json(self, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


# ── Bookmarklet（全欄位：Title/Desc/Price/Photos/Brand/Size/Condition/Category）
def _make_bookmarklet() -> str:
    js = f"""(async function(){{
var B='http://localhost:{SERVER_PORT}';
var item=await fetch(B+'/current').then(r=>r.json()).catch(()=>null);
if(!item){{alert('無法連接伺服器，請確認 Terminal 正在執行');return;}}
function sleep(ms){{return new Promise(r=>setTimeout(r,ms));}}
function fill(el,v){{
  if(!el)return;
  var P=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
  var s=Object.getOwnPropertyDescriptor(P,'value');
  if(s&&s.set)s.set.call(el,v);else el.value=v;
  ['input','change'].forEach(function(e){{el.dispatchEvent(new Event(e,{{bubbles:true}}))}});
}}
function matchText(els,text){{
  var t=text.trim().toLowerCase();
  return [...els].find(function(e){{return e.textContent.trim().toLowerCase()===t;}})
    ||[...els].find(function(e){{return e.textContent.trim().toLowerCase().includes(t);}});
}}

// ── 基本欄位 ──────────────────────────────────────────────────────────
var price=String(parseFloat((String(item.price).replace(/,/g,'').match(/[0-9]+(?:[.][0-9]+)?/)||['0'])[0])||0);
[['input[name="title"]','input[placeholder*="title" i]',item.title],
 ['textarea[name="description"]','textarea[placeholder*="desc" i]',item.description]
].forEach(function(f){{
  var el=document.querySelector(f[0])||document.querySelector(f[1]);
  if(el)fill(el,f[2]);
}});
// 價格欄是貨幣遮罩輸入框：直接設值只改畫面、不改內部狀態，
// 所以改用模擬打字（focus → 全選 → insertText → blur）
(function(){{
  var el=document.querySelector('input[name="price"]')||document.querySelector('input[placeholder*="price" i]');
  if(!el)return;
  el.focus();
  el.select();
  var ok=document.execCommand('insertText',false,price);
  if(!ok)fill(el,price);
  el.dispatchEvent(new Event('change',{{bubbles:true}}));
  el.blur();
  el.dispatchEvent(new FocusEvent('focusout',{{bubbles:true}}));
}})();

// ── 圖片上傳 ────────────────────────────────────────────────────────────
var photos=item.local_photos||[];
var fi=document.querySelector('input[type="file"]');
if(fi&&photos.length){{
  var files=await Promise.all(photos.map(function(p,i){{
    return fetch(B+'/photo/'+i).then(r=>r.blob())
      .then(b=>new File([b],p.split('/').pop()||'photo.jpg',{{type:'image/jpeg'}}));
  }}));
  var dt=new DataTransfer();
  files.forEach(f=>dt.items.add(f));
  Object.defineProperty(fi,'files',{{value:dt.files,configurable:true}});
  fi.dispatchEvent(new Event('change',{{bubbles:true}}));
  fi.dispatchEvent(new Event('input',{{bubbles:true}}));
  await sleep(1200);
}}

// ── 下拉選單（依 2026-12 Vinted 上架頁結構）────────────────────────────
var report=[];
function norm(t){{return (t||'').replace(/\\s+/g,' ').trim();}}
function key(t){{return (t||'').toLowerCase().replace(/[^a-z0-9]+/g,'');}}
function visible(e){{return !!(e&&e.offsetParent!==null);}}
async function waitFor(fn,ms){{var t0=Date.now();while(Date.now()-t0<(ms||4000)){{var r=fn();if(r)return r;await sleep(150);}}return null;}}
function typeInto(el,text){{el.focus();el.select&&el.select();if(!document.execCommand('insertText',false,text))fill(el,text);}}
function press(el){{['pointerdown','mousedown','pointerup','mouseup'].forEach(function(t){{
  var E=t.indexOf('pointer')===0&&window.PointerEvent?PointerEvent:MouseEvent;
  el.dispatchEvent(new E(t,{{bubbles:true,cancelable:true,view:window,button:0,pointerType:'mouse'}}));}});}}
async function openSelect(btn,searchSel){{
  btn.click();
  var ok=await waitFor(function(){{return btn.getAttribute('aria-expanded')==='true'||(searchSel&&document.querySelector(searchSel));}},800);
  if(!ok){{press(btn);await waitFor(function(){{return btn.getAttribute('aria-expanded')==='true'||(searchSel&&document.querySelector(searchSel));}},1500);}}
}}
function trigger(placeholder,label){{
  var v=[...document.querySelectorAll('.select-value,[data-testid$="--value"]')].find(function(e){{return norm(e.textContent)===placeholder;}});
  if(v)return v.closest('button');
  var l=[...document.querySelectorAll('label')].find(function(e){{return norm(e.textContent)===label;}});
  return l&&l.htmlFor?document.getElementById(l.htmlFor):null;
}}
function rowOf(e){{return e.closest('[role="option"],[role="menuitemradio"],[role="menuitem"],[role="radio"],li,label')||e;}}
function clickRow(e){{var r=rowOf(e);var radio=r.querySelector&&r.querySelector('input[type="radio"],input[type="checkbox"]');(radio||r).click();}}
function findOpt(test,exclude){{
  var c=[...document.querySelectorAll('li,label,[role="option"],[role="menuitemradio"],[role="menuitem"],[role="radio"],span,div')]
    .filter(function(e){{return visible(e)&&!(exclude&&exclude.contains(e))&&test(norm(e.textContent));}});
  c.sort(function(a,b){{return a.textContent.length-b.textContent.length;}});
  return c[0]||null;
}}
async function step(name,fn){{try{{var ok=await fn();report.push((ok?'✓ ':'✗ ')+name);}}catch(e){{console.warn('[Vinted]',name,e);report.push('✗ '+name);}}}}

// Category：搜尋最後一層，再點「名稱 + 上層路徑」相符的那一列
if(item.category)await step('Category',async function(){{
  var parts=item.category.split('>').map(norm).filter(Boolean),leaf=parts[parts.length-1],parent=parts.slice(0,-1).join(' > ');
  var btn=document.getElementById('category')||document.querySelector('[data-testid="catalog-select-dropdown-input"]');
  if(!btn)return false;
  await openSelect(btn,'input[placeholder="Find a category"]');
  var s=await waitFor(function(){{return document.querySelector('input[placeholder="Find a category"]');}},2000);
  if(s){{typeInto(s,leaf);await sleep(1500);}}
  // 路徑分隔符號可能是圖示，比對時只看字母數字
  var kl=key(leaf),kp=key(parent);
  function test(t){{var k=key(t);return k.indexOf(kl)===0&&(!kp||k.slice(kl.length).indexOf(kp)===0);}}
  var o=await waitFor(function(){{return findOpt(test,btn);}},2500);
  if(!o){{
    // 清單可能只顯示一部分：往下捲動再找
    var first=findOpt(function(t){{return key(t).indexOf(kl)===0;}},btn),box=first;
    while(box&&box!==document.body&&!(box.scrollHeight>box.clientHeight+10&&/(auto|scroll)/.test(getComputedStyle(box).overflowY)))box=box.parentElement;
    for(var n=0;n<25&&!o&&box&&box!==document.body;n++){{box.scrollTop+=box.clientHeight*0.8;await sleep(350);o=findOpt(test,btn);}}
  }}
  if(!o)return false;
  clickRow(o);await sleep(1200);
  return norm(btn.textContent)!=='Select a category';
}});

// Brand：選好分類後才會出現
if(item.brand)await step('Brand',async function(){{
  var btn=await waitFor(function(){{return trigger('Select a brand','Brand');}},5000);
  if(!btn)return false;
  await openSelect(btn,'input[placeholder="Search brands"]');
  var s=await waitFor(function(){{return document.querySelector('input[placeholder="Search brands"]');}},2000);
  if(s){{typeInto(s,item.brand);await sleep(1500);}}
  var b=item.brand.toLowerCase();
  var o=await waitFor(function(){{return findOpt(function(t){{return t.toLowerCase()===b;}},btn)
    ||findOpt(function(t){{var x=t.toLowerCase();return x.indexOf('use')===0&&x.indexOf(b)!==-1&&x.length<b.length+12;}},btn);}},3000);
  if(!o)return false;
  clickRow(o);await sleep(800);return true;
}});

// Condition：例如 "New with tags"（不會誤選 "New without tags"）
if(item.condition)await step('Condition',async function(){{
  var btn=await waitFor(function(){{return trigger('Select condition','Condition');}},4000);
  if(!btn)return false;
  await openSelect(btn);await sleep(600);
  var c=item.condition;
  var o=await waitFor(function(){{return findOpt(function(t){{return t.indexOf(c)===0&&t.indexOf(c+'out')!==0;}},btn);}},3000);
  if(!o)return false;
  clickRow(o);await sleep(800);return true;
}});

// Colours：例如 "Multi" 或 "Black, Gold"（最多 2 個）
if(item.colour)await step('Colour',async function(){{
  var btn=await waitFor(function(){{return trigger('Select up to 2 colours','Colours');}},4000);
  if(!btn)return false;
  await openSelect(btn);await sleep(600);
  var cols=String(item.colour).split(',').map(norm).filter(Boolean).slice(0,2),ok=true;
  for(var i=0;i<cols.length;i++){{
    var c=cols[i].toLowerCase();
    var o=await waitFor(function(){{return findOpt(function(t){{return t.toLowerCase()===c;}},btn);}},2500);
    if(o){{clickRow(o);await sleep(400);}}else ok=false;
  }}
  // 多選選單不會自己關：按 Esc，還開著就再點一次
  (document.activeElement||document.body).dispatchEvent(new KeyboardEvent('keydown',{{key:'Escape',bubbles:true}}));
  await sleep(300);
  if(btn.getAttribute('aria-expanded')==='true')btn.click();
  await sleep(300);
  return ok&&norm(btn.textContent)!=='Select up to 2 colours';
}});

// Parcel size：Small / Medium / Large
if(item.parcel_size)await step('Parcel size',async function(){{
  var p=item.parcel_size;
  var o=await waitFor(function(){{return findOpt(function(t){{return t.indexOf(p)===0&&t.length<p.length+120;}});}},4000);
  if(!o)return false;
  clickRow(o);await sleep(500);return true;
}});

// 結果提示（6 秒後消失）
(function(){{var d=document.createElement('div');
  d.textContent='Fill Vinted：'+report.join('　')+(report.some(function(r){{return r[0]==='✗';}})?'　→ ✗ 的請手動選':'');
  d.style.cssText='position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#111;color:#fff;padding:10px 16px;border-radius:8px;font:14px sans-serif;box-shadow:0 4px 16px rgba(0,0,0,.3)';
  document.body.appendChild(d);setTimeout(function(){{d.remove();}},6000);}})();

console.log('[Vinted] ✓ 填寫完成:',item.title);
}})()"""
    return "javascript:" + urllib.parse.quote(js, safe="")


def _load_category_config() -> dict:
    if CATEGORY_CONFIG_FILE.exists():
        return json.loads(CATEGORY_CONFIG_FILE.read_text())
    return {"defaults": {}, "items": {}}


def _get_item_cat_config(item: dict, cat_cfg: dict) -> dict:
    """根據 item ID 取得其 Category/Brand/Condition，找不到就用 defaults。"""
    item_id = item.get("url", "").rstrip("/").split("/")[-1]
    return cat_cfg.get("items", {}).get(item_id, cat_cfg.get("defaults", {}))


# ── Phase 3 主流程（Bookmarklet 填文字/圖片，下拉選單手動選）───────────────
async def phase3_with_nodriver(items: list[dict]) -> None:
    global _current_item

    # 啟動本地 HTTP 伺服器（Bookmarklet 從這裡拿商品資料與圖片）
    server = HTTPServer(("localhost", SERVER_PORT), _Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    Path("bookmarklet.txt").write_text(_make_bookmarklet())

    print(f"\n{'='*58}")
    print("Phase 3 / 3 — 重新上架")
    print(f"{'='*58}")
    print()
    print("  書籤 'Fill Vinted' 會自動填入：標題、描述、價格、圖片")
    print("  （書籤程式碼有更新時，請把 bookmarklet.txt 的內容貼進書籤網址欄）")
    print()
    print("每件商品流程：")
    print("  1. Chrome 點 'Sell now' 進入上架頁")
    print("  2. 點書籤 'Fill Vinted' → 自動填寫文字/圖片")
    print("  3. 手動選擇 Category / Brand / Condition / Material")
    print("  4. 檢查無誤後手動送出，回 Terminal 按 Enter 繼續下一件")
    print()

    cat_cfg = _load_category_config()

    for i, item in enumerate(items, 1):
        # 從磁碟重新讀取，讓執行中修改的 data.json 也能生效
        _iid = item.get("url", "").rstrip("/").split("/")[-1]
        _ver = _latest_version()
        _f = _ver / _iid / "data.json" if _ver else None
        if _f and _f.exists():
            item = _fix_photos(json.loads(_f.read_text()), _f.parent)
        _current_item = item
        photos = [p for p in item.get("local_photos", []) if Path(p).exists()]
        _m = re.search(r"[0-9]+(?:\.[0-9]+)?", item.get("price", "").replace(",", ""))
        price_num = f"{float(_m.group()):g}" if _m else "?"

        ic = _get_item_cat_config(item, cat_cfg)
        cat = item.get("category") or (ic.get("category", "") + (" > " + ic["subcategory"] if ic.get("subcategory") else ""))
        print(f"[{i}/{len(items)}] {item['title']}")
        print(f"  Price:     {price_num}    Photos: {len(photos)}")
        if cat:
            print(f"  Category:  搜尋「{cat.split('>')[-1].strip()}」→ 選 {cat}")
        else:
            print("  Category:  ⚠️ 無資料，請自行選擇")
        print(f"  Brand:     {item.get('brand') or ic.get('brand', '')}")
        print(f"  Condition: {item.get('condition') or ic.get('condition', '')}")
        if item.get("colour"):
            print(f"  Colour:    {item['colour']}")
        if item.get("parcel_size"):
            print(f"  Parcel:    {item['parcel_size']}")
        input("  → 送出後按 Enter 繼續下一件：")
        print(f"  ✓ [{i}/{len(items)}] 完成\n")

    server.shutdown()
    print("✓ 全部完成！")


# ── 主程式 ────────────────────────────────────────────────────────────────────
def _show_backup_list(items: list[dict]) -> None:
    """顯示備份商品清單。"""
    print(f"\n  ── 已備份商品（共 {len(items)} 件）──────────────")
    for idx, item in enumerate(items, 1):
        title = item.get("title", "?")[:40]
        price = item.get("price", "")
        brand = item.get("brand", "")
        item_id = item.get("url", "").rstrip("/").split("/")[-1]
        line = f"    {idx:2d}. [{item_id}] {title}"
        if brand:
            line += f"  ({brand})"
        if price:
            line += f"  {price}"
        print(line)
    print(f"  {'─'*50}")


def _select_backup_items(items: list[dict]) -> list[dict]:
    """讓使用者選擇要上架的商品。回傳選中的 items 列表。"""
    print(f"\n  共 {len(items)} 件已備份商品")
    print("  輸入方式：")
    print("    • 數字：1,3,5（逗號分隔）")
    print("    • 範圍：1-5")
    print("    • 混合：1,3-6,8")
    print("    • 全部：Enter（不輸入）")
    sel = input("  請選擇要上架的商品：").strip()

    if not sel:
        return items

    indices = set()
    for part in sel.split(","):
        part = part.strip()
        if "-" in part:
            try:
                a, b = part.split("-", 1)
                for n in range(int(a), int(b) + 1):
                    indices.add(n)
            except ValueError:
                pass
        else:
            try:
                indices.add(int(part))
            except ValueError:
                pass

    if not indices:
        print("  無效輸入，使用全部商品")
        return items

    selected = [items[i - 1] for i in sorted(indices) if 1 <= i <= len(items)]
    print(f"  已選擇 {len(selected)} 件商品")
    return selected


async def main() -> None:
    _migrate_flat_backup()
    latest = _latest_version()
    all_items = _load_items(latest)
    if all_items:
        others = [v.name for v in _backup_versions()[:-1]]
        print(f"發現現有備份：{len(all_items)} 件商品（版本 {latest.name}"
              + (f"；較舊版本：{', '.join(others)}" if others else "") + "）")
        _show_backup_list(all_items)
        print()
        print("請選擇：")
        print("  1 — 重新備份（Phase 1 → 2 → 3）")
        print("  2 — 跳過備份，從刪除開始（Phase 2 → 3）")
        print("  3 — 直接重新上架（Phase 3，選擇商品）")
        choice = input("輸入 1 / 2 / 3：").strip()
    else:
        all_items = []
        choice = "1"

    if choice == "3":
        if not all_items:
            print("找不到備份，請先執行 Phase 1。")
            return
        items = _select_backup_items(all_items)
        await phase3_with_nodriver(items)
        return

    # ── 選項 2 的子選項 ──────────────────────────────────────────────────────
    delete_mode = None  # "backup" 或 "wardrobe"
    if choice == "2":
        print("請選擇刪除方式：")
        print("  A — 使用備份資料刪除（從 backup 讀取商品 URL）")
        print("  B — 直接從 Wardrobe 刪除所有商品（收集最新 URL）")
        sub = input("輸入 A / B：").strip().lower()
        if sub == "b":
            delete_mode = "wardrobe"
        else:
            delete_mode = "backup"

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=HEADLESS,
            slow_mo=150,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--no-sandbox",
            ],
            ignore_default_args=["--enable-automation"],
        )
        ctx = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        await ctx.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = await ctx.new_page()
        await login(page)

        if choice == "1":
            # Phase 1：備份
            urls = await collect_urls(page)
            if not urls:
                print("找不到任何商品。")
                await browser.close()
                return
            print(f"\n{'='*50}")
            print("Phase 1 / 3 — 備份所有商品資料")
            print(f"{'='*50}")
            items = await phase_backup(page, urls)
            print(f"\n✓ 備份完成：{len(items)} 件 → {_latest_version()}/")

        elif choice == "2" and delete_mode == "wardrobe":
            # 從 Wardrobe 收集最新 URL 並刪除
            urls = await collect_urls_only(page)
            if not urls:
                print("找不到任何商品。")
                await browser.close()
                return
            # 用 URL 建立臨時 items 列表（僅含 url + title）
            items = [{"url": u, "title": u.rstrip("/").split("/")[-1]} for u in urls]

        # choice == "2" + delete_mode == "backup"：使用現有 items（從 backup 讀取）
        if choice == "2" and delete_mode == "backup":
            items = all_items

        print(f"\n{'='*50}")
        print("Phase 2 / 3 — 刪除商品")
        print(f"{'='*50}")
        if confirm(f"要刪除 {len(items)} 件商品嗎？"):
            for i, item in enumerate(items, 1):
                print(f"  [{i}/{len(items)}] 刪除：{item.get('title', item['url'])}")
                await delete_item(page, item["url"])
                await asyncio.sleep(jitter())
        else:
            print("  跳過 Phase 2")

        if not confirm("繼續 Phase 3（重新上架）？"):
            print("中止。")
            await browser.close()
            return
        await browser.close()

    await phase3_with_nodriver(items)


if __name__ == "__main__":
    asyncio.run(main())
