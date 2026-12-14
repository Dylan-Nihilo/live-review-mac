"""Read one selected Douyin page as it is rendered in an isolated browser."""

import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit


BLOCKED = re.compile(r"请先登录|登录后(?:即可|可|继续)(?:观看|查看|访问)|扫码登录抖音|完成.{0,8}验证|安全验证|访问过于频繁|访问受限|网络异常")
ENDED = re.compile(r"直播已结束|本场直播已结束|主播(?:暂未|尚未|还没|未)开播|直播间(?:暂未|尚未)开播")
LIVE = re.compile(r"直播中|正在直播")
ROOM_WAIT_MS = 15000


@dataclass
class PageSample:
    state: str
    note: str
    evidence: str
    items: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    picture: bytes | None = None
    observed: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

PLAYER = '[data-e2e="live-player"],[data-e2e="live-room-player"],[data-e2e="live-player-container"],#live-player,#douyin_live_player,#PlayerLayout'

DOM = r"""() => {
  const visible = node => !!(node && node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden');
  const text = node => visible(node) ? (node.innerText || '').trim() : '';
  const first = selectors => [...document.querySelectorAll(selectors)].find(visible);
  const dialogs = [...document.querySelectorAll('[role="dialog"],[aria-modal="true"],[data-e2e="login-modal"]')].map(text).join(' ');
  const player = first('PLAYER_SELECTOR');
  const profile = first('[data-e2e="user-info"],[data-e2e="user-info-wrapper"],[data-e2e="user-header"]');
  const badge = first('[data-e2e="user-info-living"]');
  const profileLinks = profile ? [...profile.querySelectorAll('a[href]')] : [];
  if (profile && badge) profileLinks.push(badge.closest('a[href]'), ...badge.querySelectorAll('a[href]'));
  const liveLink = profileLinks.find(a => visible(a) && /直播中|正在直播|进入直播间/.test(text(a)) && /^https:\/\/live\.douyin\.com\/[\w-]+(?:[/?#]|$)/.test(a.href));
  const liveVideo = player && [...player.querySelectorAll('video')].some(v => visible(v) && !v.paused && v.readyState >= 2 && v.currentTime > 0);
  const metrics = {};
  if (location.hostname === 'live.douyin.com') {
    const audience = first('[data-e2e="live-room-audience"]');
    const count = text(audience);
    if (audience && /在线观众/.test(text(audience.parentElement)) && /^[\d,，]+(?:\.\d+)?[万亿wW]?\+?$/.test(count))
      metrics.viewers_count = count;
    const identityBar = first('[data-e2e="rooom-info-bar-anchor"],[data-e2e="room-info-bar-anchor"]');
    const likes = text(identityBar).match(/([\d,，]+(?:\.\d+)?[万亿wW]?\+?)\s*本场点赞/);
    if (likes) metrics.likes_count = likes[1];
  }
  const cards = [...document.querySelectorAll('[data-e2e="live-product-list"] a[href], [data-e2e="live-shopping-cart"] a[href], [aria-label="直播间商品"] a[href], [data-e2e="yellowCart-container"] a[href]')];
  const items = [];
  for (const a of cards) {
    if (!visible(a)) continue;
    const u = new URL(a.href);
    if (!['haohuo.jinritemai.com','www.douyin.com'].includes(u.hostname)) continue;
    const id = u.searchParams.get('id') || u.searchParams.get('product_id');
    const content = text(a);
    if (!id || !/^\d+$/.test(id) || !content) continue;
    const price = content.match(/[¥￥]\s*([\d,.]+)/);
    const name = a.getAttribute('aria-label') || content.split('\n').find(t => t.trim() && !/^[¥￥\d]/.test(t.trim()));
    if (name) items.push({name:name.trim(), product_id:id, product_url:u.href, seen_price:price ? price[1] : ''});
  }
  return {title:document.title, dialogs, body:text(document.body).slice(0,3000),
    nickname:text(first('[data-e2e="live-room-nickname"]')), player:text(player), profile:[text(profile),text(badge),text(liveLink)].join(' '), liveLink:liveLink?.href || '', liveVideo:!!liveVideo, items, metrics};
}""".replace("PLAYER_SELECTOR", PLAYER)


def account_target(value):
    value = value.strip().replace(r"\://", "://")
    found = re.search(r"https?://[^\s<>「」【】]+", value)
    if found:
        u = urlsplit(found.group().rstrip("。，；、！？)."))
        hosts = {"www.douyin.com", "douyin.com", "live.douyin.com", "v.douyin.com", "www.iesdouyin.com"}
        if u.hostname not in hosts or u.username or u.password or u.port:
            raise ValueError("请输入抖音主页、直播间、分享短链或抖音号")
        path = u.path.rstrip("/")
        parts = path.strip("/").split("/")
        key = ""
        if u.hostname == "live.douyin.com" and parts[0]:
            key = "room_" + parts[0]
        elif len(parts) >= 2 and parts[-2] == "user":
            key = "user_" + parts[-1]
        elif u.hostname == "v.douyin.com" and parts[0]:
            pass
        else:
            raise ValueError("请提供个人主页或直播间入口")
        return "https://" + u.hostname + path, key
    handle = re.sub(r"^(?:抖音号\s*[:：]?\s*|@)", "", value)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", handle):
        raise ValueError("请输入抖音号或完整的主页／直播间链接")
    return "https://www.douyin.com/search/" + quote(handle) + "?type=user", handle


def allowed_page(url):
    u = urlsplit(url)
    return (u.scheme in {"http", "https"} and u.hostname in
            {"douyin.com","www.douyin.com","v.douyin.com","live.douyin.com","www.iesdouyin.com"}
            and not u.username and not u.password and not u.port)


def assess(url, snap):
    if not allowed_page(url):
        return "unknown", "页面离开抖音账号入口，未确认身份。"
    u = urlsplit(url)
    if BLOCKED.search(snap["dialogs"]+" "+snap["title"]) or (not snap["player"] and BLOCKED.search(snap["body"])):
        return "unknown", "页面显示登录、验证或访问提示，未确认直播状态。"
    if u.hostname == "live.douyin.com" and u.path.strip("/"):
        if ENDED.search(snap["player"]):
            return "offline", "当前直播播放器明确提示已结束或尚未开播。"
        if snap["liveVideo"] and LIVE.search(snap["player"]):
            return "live", "当前直播播放器中视频正在播放，且可见在播标记。"
        if snap["liveVideo"] and snap.get("nickname") and snap.get("metrics"):
            return "live", "直播间播放器正在播放，且可核对主播名称和本场读数。"
        return "unknown", "当前直播间未同时提供可确认的播放器状态和在播／下播提示。"
    if "user" in u.path.split("/") and snap["liveLink"] and LIVE.search(snap["profile"]):
        return "live", "当前账号的主页信息区显示在播标记和直播间入口。"
    if u.path.startswith("/search/"):
        return "unknown", "搜索结果不能确认账号身份，请核对后使用准确的主页或直播间链接。"
    return "unknown", "账号页面没有明确的直播状态提示。"


def exact_profile(page, handle):
    """Resolve a handle only when a visible user card twice identifies the same account."""
    matches = page.evaluate(r"""handle => {
      const output = new Set();
      for (const card of document.querySelectorAll('[data-e2e="search-user-card"],[data-e2e="user-card"]')) {
        if (!card.getClientRects().length) continue;
        const m = (card.innerText || '').match(/抖音号\s*[:：]\s*([\w.-]+)/);
        if (!m || m[1] !== handle) continue;
        for (const a of card.querySelectorAll('a[href]')) {
          const u = new URL(a.href);
          if (u.hostname === 'www.douyin.com' && /^\/user\/[^/]+\/?$/.test(u.pathname)) output.add(u.origin+u.pathname);
        }
      }
      return [...output];
    }""", handle)
    return matches[0] if len(matches) == 1 else None


def screenshot(page):
    session = page.context.new_cdp_session(page)
    try:
        frame = session.send("Page.captureScreenshot", {"format":"jpeg","quality":72})
        return base64.b64decode(frame["data"])
    finally:
        session.detach()


def read_shelf(page, result):
    from playwright.sync_api import Error, TimeoutError
    cart = page.locator('[data-e2e="yellowCart-container"]').get_by_text("全部商品", exact=True).first
    if not cart.is_visible():
        return
    try:
        cart.click(timeout=2500)
        try:
            page.wait_for_function(r"""() => {
              const visible = e => !!(e && e.getClientRects().length);
              const login = [...document.querySelectorAll('[role="dialog"], [data-e2e="login-modal"], input[type=password]')].some(visible)
                 || /扫码登录|验证码登录|登录后查看商品/.test(document.body.innerText);
              return login || [...document.querySelectorAll('[data-e2e="live-product-list"] a, [data-e2e="live-shopping-cart"] a, [aria-label="直播间商品"] a, [data-e2e="yellowCart-container"] a')].some(visible);
            }""", timeout=3500)
        except TimeoutError:
            pass
        if page.url.split("?")[0].rstrip("/") != result.evidence.rstrip("/"):
            return
        drawer = page.evaluate(DOM)
        if page.get_by_text("扫码登录",exact=True).first.is_visible() or re.search(r"扫码登录|验证码登录|登录后查看商品", drawer["dialogs"]+" "+drawer["body"]):
            result.note += " 打开商品列表时页面要求登录。"
        elif drawer["items"]:
            result.items = drawer["items"]
            if not result.metrics:
                result.picture = screenshot(page)
    except Error:
        result.note += " 本次商品面板未正常展开。"


def read_page(page, target, resolve_handle=True, *, open_shelf=True):
    from playwright.sync_api import Error, TimeoutError as BrowserTimeout
    page.set_default_timeout(4000)
    response = page.goto(target, wait_until="domcontentloaded", timeout=18000)
    if response and response.status >= 400:
        return PageSample("unknown", f"账号页面返回 HTTP {response.status}，本次访问未能确认直播状态。", target)
    if not allowed_page(page.url):
        return PageSample("unknown", "页面未停留在抖音账号入口，未确认身份。", target)
    requested, final = urlsplit(target), urlsplit(page.url)
    if requested.hostname == "live.douyin.com" and (final.hostname, final.path.rstrip("/")) != (requested.hostname, requested.path.rstrip("/")):
        return PageSample("unknown", "页面离开了指定直播间，本次结果待核实。", target)
    # Give the public page a bounded opportunity to render its player or identity.
    signals = '[data-e2e="user-info"],[data-e2e="user-header"],[data-e2e="live-player"],[data-e2e="live-room-audience"],[data-e2e="live-room-nickname"],#live-player,[role="dialog"],[data-e2e="search-user-card"]'
    try:
        page.locator(signals).first.wait_for(state="visible", timeout=3500)
    except BrowserTimeout:
        pass
    path = urlsplit(page.url).path
    if resolve_handle and path.startswith("/search/"):
        profile = exact_profile(page, unquote(path.split("/")[-1]))
        if profile:
            return read_page(page, profile, resolve_handle=False, open_shelf=open_shelf)
    is_room = urlsplit(page.url).hostname == "live.douyin.com"
    if is_room:
        # The player shell becomes visible before the room's counters hydrate.
        try:
            page.wait_for_function(r"""() => {
              const read = s => document.querySelector(s)?.innerText?.trim() || '';
              const viewers = read('[data-e2e="live-room-audience"]');
              const anchor = read('[data-e2e="rooom-info-bar-anchor"],[data-e2e="room-info-bar-anchor"]');
              return (/^\d/.test(viewers) && /本场点赞/.test(anchor))
                || /直播已结束|尚未开播|暂未开播/.test(read('[data-e2e="live-player"],#live-player'))
                || /安全验证|扫码登录/.test(read('[role="dialog"],[data-e2e="login-modal"]'));
            }""", timeout=ROOM_WAIT_MS)
        except BrowserTimeout:
            pass
    snap = page.evaluate(DOM)
    state, note = assess(page.url, snap)
    if state == "unknown" and ("访问提示" in note or not allowed_page(page.url)):
        return PageSample(state, note, target)
    url = page.url.split("?")[0] if not path.startswith("/search/") else target
    result = PageSample(state, note, url, snap["items"] if is_room else [], snap["metrics"] if is_room else {})
    try:
        if not is_room:
            try:
                page.wait_for_load_state("load", timeout=2500)
            except BrowserTimeout:
                pass
        result.picture = screenshot(page)
    except Error:
        result.note += " 已读取页面文字，截图未保存。"
    if open_shelf and is_room and not result.items and state != "offline":
        read_shelf(page, result)
    if state == "live" and "user" in path.split("/") and snap["liveLink"]:
        try:
            room = read_page(page, snap["liveLink"], resolve_handle=False, open_shelf=open_shelf)
            if room.state == "offline":
                room.state, room.note = "unknown", "账号主页标记在播，但其直播间提示已结束，待复核。"
                return room
            if room.items or room.metrics or room.state == "live":
                room.state = state
                shelf_note = " 商品列表要求登录。" if "要求登录" in room.note else ""
                if not room.items and not shelf_note:
                    shelf_note = " 本次未取得可核实的商品和价格。"
                room.note = "主页标记在播，数据取自该账号关联的直播间。" + shelf_note
                return room
        except Error:
            pass
        result.note += " 关联直播间本次未取得可核实的指标或商品。"
    return result
