import os
import sqlite3
import hmac
import math
import time
import random
import threading
from contextlib import closing
from html import escape
from functools import wraps

import requests
try:
    import schedule
except ImportError:
    schedule = None

from flask import Flask, request, abort, Response
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError, LineBotApiError
from linebot.models import (
    MessageEvent,
    TextMessage,
    LocationMessage,
    TextSendMessage,
    FlexSendMessage,
    BubbleContainer,
    CarouselContainer,
    BoxComponent,
    TextComponent,
    ButtonComponent,
    MessageAction,
)

app = Flask(__name__)

LINE_CHANNEL_SECRET = os.getenv("LINE_CHANNEL_SECRET", "")
LINE_CHANNEL_ACCESS_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASS", "")
VIP_USERS = []

handler = WebhookHandler(LINE_CHANNEL_SECRET) if LINE_CHANNEL_SECRET else None
line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN) if LINE_CHANNEL_ACCESS_TOKEN else None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "bot_users.db")

NEARBY_RADIUS_M = 300
SAME_STORE_DIST_M = 35
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
latest_nearby_stores_map = {}


def get_db_connection():
    return sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)


def init_db():
    with closing(get_db_connection()) as conn:
        with conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    wishlist TEXT,
                    target_stores TEXT,
                    is_paused INTEGER,
                    last_signature TEXT,
                    lat REAL,
                    lng REAL
                )
            """)
            columns = {row[1] for row in cursor.execute("PRAGMA table_info(users)")}
            for column in ("lat", "lng"):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE users ADD COLUMN {column} REAL")


def get_user_data(user_id):
    with closing(get_db_connection()) as conn:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT wishlist, target_stores, is_paused, last_signature, lat, lng FROM users WHERE user_id = ?",
                (user_id,),
            )
            row = cursor.fetchone()
            if not row:
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO users (user_id, wishlist, target_stores, is_paused, last_signature, lat, lng)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, "", "", 0, "", None, None),
                )
                cursor.execute(
                    "SELECT wishlist, target_stores, is_paused, last_signature, lat, lng FROM users WHERE user_id = ?",
                    (user_id,),
                )
                row = cursor.fetchone()

    wishlist, target_stores, is_paused, last_signature, lat, lng = row or ("", "", 0, "", None, None)
    wish_list = [w.strip() for w in wishlist.split(",") if w.strip()] if wishlist else []
    store_list = [s.strip() for s in target_stores.split(",") if s.strip()] if target_stores else []
    return wish_list, store_list, bool(is_paused), last_signature or "", lat, lng


def update_user_data(user_id, wishlist=None, target_stores=None, is_paused=None, last_signature=None, lat=None, lng=None):
    cw, cs, cp, csig, clat, clng = get_user_data(user_id)
    new_wish = ",".join(wishlist) if wishlist is not None else ",".join(cw)
    new_stores = ",".join(target_stores) if target_stores is not None else ",".join(cs)
    new_paused = int(is_paused) if is_paused is not None else int(cp)
    new_sig = last_signature if last_signature is not None else csig
    new_lat = lat if lat is not None else clat
    new_lng = lng if lng is not None else clng

    with closing(get_db_connection()) as conn:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE users
                SET wishlist = ?, target_stores = ?, is_paused = ?, last_signature = ?, lat = ?, lng = ?
                WHERE user_id = ?
                """,
                (new_wish, new_stores, new_paused, new_sig, new_lat, new_lng, user_id),
            )


def normalize_store_name(name):
    cleaned = (name or "").replace("全家便利商店", "").replace("全家", "").replace("FamilyMart", "")
    return "".join(cleaned.split())


def parse_store_entry(entry_str, default_lat=None, default_lng=None):
    parts = entry_str.split("|")
    if len(parts) == 3:
        try:
            return parts[0], float(parts[1]), float(parts[2])
        except ValueError:
            pass
    return entry_str, default_lat, default_lng


def format_store_names(target_stores):
    return [parse_store_entry(s)[0] for s in target_stores]


def needs_location_setup(target_stores, lat, lng):
    return (not target_stores) and (lat is None or lng is None)


THEMES = {
    "螞蟻人": [
        "category:176",
        "category:181",
        "category:182",
        "category:192",
    ],
    "健康寶寶": [
        "group:F",
        "category:141",
    ],
    "微波懶人": [
        "group:B",
        "category:112",
        "category:122",
        "category:124",
        "category:153",
        "category:B51",
        "category:B52",
    ],
    "飯桶": [
        "group:A",
        "group:B",
    ],
    "嘴饞族": [
        "category:154",
        "category:155",
        "category:B51",
        "category:B52",
    ],
    "雜食動物": [
        "全品項",
    ],
}

CODE_LABELS = {
    "group:A": "飯糰手卷",
    "group:B": "飯類主食",
    "group:F": "蔬果",
    "category:112": "熱湯麵",
    "category:122": "熱食麵",
    "category:124": "義大利麵",
    "category:141": "沙拉",
    "category:153": "湯品",
    "category:154": "滷味",
    "category:155": "特色小吃",
    "category:176": "手工甜點",
    "category:181": "甜麵包",
    "category:182": "丹麥麵包",
    "category:192": "蛋糕",
    "category:B51": "麵點",
    "category:B52": "烤炸物",
}


def format_wishlist_display(wishlist):
    if not wishlist:
        return "（目前為空）"
    current_set = set(wishlist)
    theme_tags = [
        f"【{name}主題】"
        for name, items in THEMES.items()
        if set(items) == current_set
    ]
    readable = []
    for item in wishlist:
        label = CODE_LABELS.get(item, item)
        if label not in readable:
            readable.append(label)
    items_text = "、".join(readable)
    return f"{theme_tags[0]} {items_text}" if theme_tags else items_text


THEME_BUTTON_STYLES = {
    "螞蟻人": {"label": "🍰 螞蟻人", "color": "#FDEBC2"},
    "健康寶寶": {"label": "🥗 健康寶寶", "color": "#A4DCB8"},
    "微波懶人": {"label": "🍱 微波懶人", "color": "#B3D9F7"},
    "飯桶": {"label": "🍚 飯桶", "color": "#F9C299"},
    "嘴饞族": {"label": "🍗 嘴饞族", "color": "#F59E98"},
    "雜食動物": {"label": "🐷 雜食動物", "color": "#C5B2E6"},
}


def get_other_themes(user_wishlist):
    current_set = set(user_wishlist or [])
    return [name for name, items in THEMES.items() if set(items) != current_set]


def get_location_guide_text(prefix=""):
    head = f"{prefix}\n" if prefix else ""
    return (
        f"{head}📍 尚未設定定位或預設門市喔！\n"
        "請點擊左下角「＋」傳送【位置資訊】，或輸入「新增門市 店名」（例如：新增門市 台大店）即可開始查詢。"
    )


def _send_reply(reply_token, messages):
    if line_bot_api is None:
        for msg in messages:
            if isinstance(msg, TextSendMessage):
                print(f"\n🤖 [LINE 回覆文字]\n{msg.text}")
            elif isinstance(msg, FlexSendMessage):
                print(f"\n🃏 [LINE 回覆 Flex 卡片] alt_text={msg.alt_text}")
        return
    try:
        line_bot_api.reply_message(reply_token, messages)
    except LineBotApiError as e:
        print(f"LINE reply_message 失敗: {e}")


def reply_with_menu_simple(reply_token, text_content, user_wishlist):
    other_themes = get_other_themes(user_wishlist)
    theme_buttons = []
    for t_name in other_themes:
        style_info = THEME_BUTTON_STYLES.get(t_name)
        if not style_info:
            continue
        theme_buttons.append(
            BoxComponent(
                layout="vertical",
                background_color=style_info["color"],
                corner_radius="md",
                padding_all="11px",
                action=MessageAction(
                    label=style_info["label"],
                    text=t_name,
                ),
                contents=[
                    TextComponent(
                        text=style_info["label"],
                        weight="bold",
                        size="md",
                        color="#222222",
                        align="center",
                    )
                ],
            )
        )

    menu_bubble = BubbleContainer(
        body=BoxComponent(
            layout="vertical",
            contents=[
                TextComponent(
                    text="🎨 切換飲食主題",
                    weight="bold",
                    size="lg",
                    color="#1F2421",
                ),
                TextComponent(
                    text="想換個口味嗎？點擊直接套用：",
                    size="sm",
                    color="#666666",
                    margin="md",
                    wrap=True,
                ),
            ],
        ),
        footer=BoxComponent(
            layout="vertical",
            spacing="sm",
            contents=theme_buttons,
        ) if theme_buttons else None,
    )

    flex_message = FlexSendMessage(
        alt_text="切換主題選單",
        contents=menu_bubble,
    )
    _send_reply(reply_token, [TextSendMessage(text=text_content), flex_message])


def _stock_badge(qty):
    if qty == 1:
        return "🔥 剩 1 個", "#D9534F"
    if qty == 2:
        return "剩 2 個", "#D9822B"
    return f"剩 {qty} 個", "#2E8B57"


def build_store_carousel_flex(matches):
    store_map = {}
    for item in matches:
        store_map.setdefault(item["store"], []).append(item)

    bubbles = []
    for store_name, items in list(store_map.items())[:10]:
        body_contents = [
            TextComponent(
                text="🏫 友善食光分店",
                weight="bold",
                size="xs",
                color="#2E8B57",
            ),
            TextComponent(
                text=store_name,
                weight="bold",
                size="xl",
                color="#1F2421",
                margin="xs",
                wrap=True,
            ),
        ]

        for idx, it in enumerate(items[:5]):
            badge_text, badge_color = _stock_badge(it.get("qty", 0))
            body_contents.append(
                BoxComponent(
                    layout="horizontal",
                    margin="lg" if idx == 0 else "sm",
                    contents=[
                        TextComponent(
                            text=it.get("name", ""),
                            size="sm",
                            color="#333333",
                            flex=4,
                            wrap=True,
                        ),
                        TextComponent(
                            text=badge_text,
                            size="sm",
                            weight="bold",
                            color=badge_color,
                            align="end",
                            flex=2,
                        ),
                    ],
                )
            )

        if len(items) > 5:
            body_contents.append(
                TextComponent(
                    text=f"...還有 {len(items) - 5} 項商品",
                    size="xs",
                    color="#888888",
                    margin="sm",
                )
            )

        short_name = normalize_store_name(store_name) or store_name
        btn_label = f"📋 查看本店全部 ({len(items)}項)"
        bubble = BubbleContainer(
            body=BoxComponent(layout="vertical", contents=body_contents),
            footer=BoxComponent(
                layout="vertical",
                contents=[
                    BoxComponent(
                        layout="vertical",
                        background_color="#A4DCB8",
                        corner_radius="md",
                        padding_all="11px",
                        action=MessageAction(
                            label=btn_label,
                            text=f"查詢門市 {short_name}",
                        ),
                        contents=[
                            TextComponent(
                                text=btn_label,
                                weight="bold",
                                size="sm",
                                color="#1F2421",
                                align="center",
                            )
                        ],
                    )
                ],
            ),
        )
        bubbles.append(bubble)

    return FlexSendMessage(
        alt_text="全家友善食光庫存結果",
        contents=CarouselContainer(contents=bubbles),
    )


def reply_with_store_carousel(reply_token, intro_text, matches, wishlist):
    if not matches:
        reply_with_menu_simple(reply_token, intro_text, wishlist)
        return
    carousel_msg = build_store_carousel_flex(matches)
    _send_reply(reply_token, [TextSendMessage(text=intro_text), carousel_msg])


def push_store_carousel(user_id, matches):
    if not matches:
        return True
    carousel_msg = build_store_carousel_flex(matches)
    header_msg = TextSendMessage(text="🚨 發現目標友善食光商品上架或即將完售！")
    if line_bot_api is None:
        print(f"\n📲 [LINE 主動推播模擬] 對象：{user_id}，共 {len(matches)} 項商品")
        return True
    try:
        line_bot_api.push_message(user_id, [header_msg, carousel_msg])
        return True
    except LineBotApiError as e:
        if getattr(e, "status_code", None) == 429:
            print("⚠️ LINE 每月主動推播額度已達上限 (429)，暫停推播。")
            return "RATE_LIMIT"
        print(f"LINE push_message 失敗 ({user_id}): {e}")
        return False


def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def geocode_store_name(store_name):
    query = store_name if "全家" in store_name else f"全家便利商店 {store_name}"
    url = "https://nominatim.openstreetmap.org/search"
    headers = {"User-Agent": "FamilyMartFriendlyLightBot/1.0"}
    params = {"q": query, "format": "json", "limit": 1, "countrycodes": "tw"}
    try:
        res = requests.get(url, headers=headers, params=params, timeout=10)
        if res.status_code == 200 and res.json():
            first = res.json()[0]
            return float(first["lat"]), float(first["lon"])
    except Exception as e:
        print(f"地理編碼查詢失敗 ({store_name}): {e}")
    return None, None


def fetch_family_stores(lat, lng, timeout=20):
    url = "https://stamp.family.com.tw/api/maps/MapProductInfo"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/json",
    }
    payload = {
        "OldPKeys": [],
        "PostInfo": "",
        "Latitude": lat,
        "Longitude": lng,
        "ProjectCode": "202106302",
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        response.raise_for_status()
    except requests.exceptions.Timeout:
        print("全家 API 回應逾時")
        return []
    except requests.exceptions.ConnectionError:
        print("無法連線至全家 API")
        return []
    except requests.exceptions.RequestException as e:
        print(f"HTTP 請求錯誤：{e}")
        return []

    if response.status_code != 200:
        print(f"全家 API 非預期狀態碼：{response.status_code}")
        return []

    try:
        result = response.json()
    except ValueError:
        print("JSON 資料解析失敗")
        return []

    if not isinstance(result, dict) or result.get("code") != 1:
        print("全家 API 回傳非成功狀態或格式異常")
        return []

    stores = result.get("data")
    if not isinstance(stores, list):
        print("全家 API 的 data 格式異常")
        return []

    return stores


def get_and_filter_data(wishlist, target_stores, lat=None, lng=None, radius_meters=None):
    if not wishlist or needs_location_setup(target_stores, lat, lng):
        return []

    group_codes = []
    category_codes = []
    keywords = []

    for wish in wishlist:
        if not wish or not wish.strip() or wish in ("group:", "category:"):
            continue
        if wish.startswith("group:"):
            group_codes.append(wish.split(":", 1)[1])
        elif wish.startswith("category:"):
            category_codes.append(wish.split(":", 1)[1])
        else:
            keywords.append(wish)

    search_points = []
    norm_targets = []

    if radius_meters is not None or not target_stores:
        if lat is not None and lng is not None:
            search_points.append((lat, lng))
    else:
        for s_entry in target_stores:
            s_name, s_lat, s_lng = parse_store_entry(s_entry, lat, lng)
            norm_targets.append(normalize_store_name(s_name))
            if s_lat is None or s_lng is None:
                print(f"門市座標缺失：{s_name}")
                continue
            if not any(
                calculate_distance(s_lat, s_lng, plat, plng) < 3000
                for plat, plng in search_points
            ):
                search_points.append((s_lat, s_lng))

    found_items = []

    for q_lat, q_lng in search_points:
        for store in fetch_family_stores(q_lat, q_lng):
            store_name = store.get("name") or ""
            norm_store = normalize_store_name(store_name)
            store_lat = store.get("latitude")
            store_lng = store.get("longitude")

            if radius_meters is not None:
                if store_lat is None or store_lng is None:
                    continue
                try:
                    distance = calculate_distance(
                        q_lat, q_lng, float(store_lat), float(store_lng)
                    )
                except (TypeError, ValueError):
                    continue
                if distance > radius_meters:
                    continue
            elif radius_meters is None:
                if norm_targets and not any(
                    t and (t in norm_store or norm_store in t) for t in norm_targets
                ):
                    continue

            for info in store.get("info") or []:
                group_code = info.get("code") or ""
                for category in info.get("categories") or []:
                    category_code = category.get("code") or ""
                    for product in category.get("products") or []:
                        prod_name = product.get("name") or ""
                        qty = product.get("qty") or 0
                        if qty > 0 and (
                            "全品項" in wishlist
                            or group_code in group_codes
                            or category_code in category_codes
                            or any(word in prod_name for word in keywords)
                        ):
                            item_info = {
                                "store": store_name,
                                "name": prod_name,
                                "qty": qty,
                            }
                            if item_info not in found_items:
                                found_items.append(item_info)

    return found_items


def to_coord(lat, lng):
    try:
        return float(lat), float(lng)
    except (TypeError, ValueError):
        return None


def nearby_from_family(raw_stores, lat, lng, radius=NEARBY_RADIUS_M):
    result = []
    for s in raw_stores or []:
        coord = to_coord(s.get("latitude"), s.get("longitude"))
        if not coord:
            continue
        dist = calculate_distance(lat, lng, *coord)
        if dist <= radius:
            name = s.get("name") or "未知店名"
            result.append({
                "key": name,
                "display": name,
                "lat": coord[0],
                "lng": coord[1],
                "dist": dist,
                "has_stock": True,
                "raw": s,
            })
    return result


def osm_store_names(tags):
    tags = tags or {}
    branch = (tags.get("branch") or "").strip()
    raw_name = (tags.get("name") or "全家便利商店").strip()
    if branch:
        key = branch if branch.endswith("店") else f"{branch}店"
        return key, f"全家 {key}"
    key = raw_name.replace("全家便利商店", "").replace("FamilyMart", "").strip() or "全家"
    return key, raw_name


def nearby_from_osm(lat, lng, radius=NEARBY_RADIUS_M):
    query = f"""
    [out:json][timeout:10];
    (
      node["name"~"全家|FamilyMart",i](around:{radius},{lat},{lng});
      way["name"~"全家|FamilyMart",i](around:{radius},{lat},{lng});
    );
    out center;
    """
    try:
        res = requests.post(OVERPASS_URL, data={"data": query}, timeout=10)
        res.raise_for_status()
        elements = res.json().get("elements") or []
    except Exception as e:
        print(f"Overpass 補齊周邊門市發生錯誤: {e}")
        return []

    result = []
    for el in elements:
        center = el.get("center") or {}
        coord = to_coord(el.get("lat", center.get("lat")), el.get("lon", center.get("lon")))
        if not coord:
            continue
        key, display = osm_store_names(el.get("tags"))
        result.append({
            "key": key,
            "display": display,
            "lat": coord[0],
            "lng": coord[1],
            "dist": calculate_distance(lat, lng, *coord),
            "has_stock": False,
            "raw": None,
        })
    return result


def merge_nearby_stores(primary, secondary, same_dist=SAME_STORE_DIST_M):
    merged = list(primary)
    for s in secondary:
        if not any(calculate_distance(s["lat"], s["lng"], m["lat"], m["lng"]) < same_dist for m in merged):
            merged.append(s)
    return sorted(merged, key=lambda s: s["dist"])


def collect_matching_products(store, wishlist):
    store = store or {}
    store_name = store.get("name") or ""
    items = []
    for info in store.get("info") or []:
        group_code = info.get("code") or ""
        for category in info.get("categories") or []:
            category_code = category.get("code") or ""
            for product in category.get("products") or []:
                prod_name = product.get("name") or ""
                qty = product.get("qty") or 0
                matched = (
                    "全品項" in wishlist
                    or f"group:{group_code}" in wishlist
                    or f"category:{category_code}" in wishlist
                    or any(
                        wish in prod_name
                        for wish in wishlist
                        if not wish.startswith(("group:", "category:"))
                    )
                )
                if matched and qty > 0:
                    item_info = {"store": store_name, "name": prod_name, "qty": qty}
                    if item_info not in items:
                        items.append(item_info)
    return items


def build_location_intro(stores, match_count):
    if not stores:
        return f"📍 定位成功！但周圍 {NEARBY_RADIUS_M} 公尺內沒有偵測到全家便利商店喔。"
    lines = [
        f"• {s['display']}（{int(s['dist'])}m，{'有折扣品項' if s['has_stock'] else '目前無折扣品項'}）"
        for s in stores
    ]
    return (
        f"📍 定位成功！{NEARBY_RADIUS_M} 公尺內共偵測到 {len(stores)} 間全家：\n"
        + "\n".join(lines)
        + f"\n\n🔍 符合願望清單的折扣商品共 {match_count} 項。\n"
        "💡 喜歡此區域可直接回傳【設為預設】（無庫存門市也會一併加入監控）！"
    )


def handle_location(event):
    user_id = event.source.user_id
    lat = event.message.latitude
    lng = event.message.longitude

    update_user_data(user_id, lat=lat, lng=lng)
    wishlist = get_user_data(user_id)[0]

    raw_stores = fetch_family_stores(lat, lng, timeout=15)
    family_stores = nearby_from_family(raw_stores, lat, lng)
    nearby = merge_nearby_stores(family_stores, nearby_from_osm(lat, lng))

    latest_nearby_stores_map[user_id] = [f"{s['key']}|{s['lat']}|{s['lng']}" for s in nearby]
    matches = [item for s in family_stores for item in collect_matching_products(s["raw"], wishlist)]

    intro_text = build_location_intro(nearby, len(matches))
    reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)


if handler is not None:
    @handler.add(MessageEvent, message=LocationMessage)
    def on_location_message(event):
        handle_location(event)


def generate_signature(matches):
    state_list = []
    for i in matches:
        is_last_one = "1" if i["qty"] == 1 else "0"
        state_list.append(f"{i['store']}:{i['name']}:{is_last_one}")
    return "_".join(sorted(list(set(state_list))))


def should_trigger_push(matches, last_signature):
    if not last_signature:
        return True

    old_map = {}
    for entry in last_signature.split("_"):
        parts = entry.split(":")
        if len(parts) == 3:
            key = f"{parts[0]}:{parts[1]}"
            old_map[key] = parts[2]

    for i in matches:
        key = f"{i['store']}:{i['name']}"
        is_last_one = "1" if i["qty"] == 1 else "0"

        if key not in old_map:
            return True
        if old_map[key] == "0" and is_last_one == "1":
            return True

    return False


def sniper_job_for_all_users():
    print(f"[{time.strftime('%H:%M:%S')}] 🚀 啟動多人全家友善食光定時掃描...")
    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, wishlist, target_stores, is_paused, last_signature, lat, lng FROM users")
        rows = cursor.fetchall()

    for row in rows:
        user_id, wishlist_str, stores_str, is_paused_int, last_signature, lat, lng = row
        wishlist = [w.strip() for w in wishlist_str.split(",") if w.strip()] if wishlist_str else []
        target_stores = [s.strip() for s in stores_str.split(",") if s.strip()] if stores_str else []
        is_paused = bool(is_paused_int)
        last_signature = last_signature or ""

        if is_paused or not wishlist:
            continue
        if VIP_USERS and user_id not in VIP_USERS:
            continue
        if needs_location_setup(target_stores, lat, lng):
            continue

        time.sleep(random.uniform(0.3, 1.0))

        radius = None if target_stores else 300
        matches = get_and_filter_data(
            wishlist, target_stores, lat=lat, lng=lng, radius_meters=radius
        )

        if not matches:
            if last_signature != "":
                update_user_data(user_id, last_signature="")
            continue

        current_signature = generate_signature(matches)
        if current_signature == last_signature:
            continue

        if not should_trigger_push(matches, last_signature):
            update_user_data(user_id, last_signature=current_signature)
            print(f"🤫 [{user_id}] 僅部分商品售出下架，靜默更新特徵碼不推播。")
            continue

        push_result = push_store_carousel(user_id, matches)
        if push_result == "RATE_LIMIT":
            break
        if push_result:
            update_user_data(user_id, last_signature=current_signature)
            print(f"✅ 已向 [{user_id}] 發送主動推播並更新特徵碼。")


def reset_meal_status_for_all():
    with closing(get_db_connection()) as conn:
        with conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE users SET is_paused = 0")
    print(f"[{time.strftime('%H:%M:%S')}] ⏰ 已到達用餐時間，全體使用者解除休息狀態！")


def run_scheduler():
    if schedule is None:
        print("⚠️ 未安裝 schedule 套件，背景自動排程未啟動（不影響手動查詢功能）。")
        return

    for wake_time in ("10:00", "16:55"):
        schedule.every().day.at(wake_time).do(reset_meal_status_for_all)

    for scan_time in ("11:00", "12:00", "13:00", "17:00", "18:00", "19:00", "20:00"):
        schedule.every().day.at(scan_time).do(sniper_job_for_all_users)

    print("📅 背景定時排程執行緒已啟動（10:00/16:55 喚醒；11-13 & 17-20 整點掃描）。")
    while True:
        try:
            schedule.run_pending()
        except Exception as e:
            print(f"排程執行發生錯誤: {e}")
        time.sleep(1)


def cmd_switch_theme(event, user_id, theme_name, target_stores, user_lat, user_lng):
    wishlist = list(THEMES[theme_name])
    update_user_data(user_id, wishlist=wishlist, is_paused=False, last_signature="")

    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_msg = get_location_guide_text(f"🎉 已為您切換至【{theme_name}】主題！")
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
        return

    radius = None if target_stores else 300
    matches = get_and_filter_data(
        wishlist, target_stores, lat=user_lat, lng=user_lng, radius_meters=radius
    )
    intro_text = (
        f"🎉 已切換至【{theme_name}】主題！\n"
        f"🔍 即時查詢結果：找到 {len(matches)} 項商品。"
    )
    reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)


def cmd_random_pick(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng):
    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
        return

    radius = None if target_stores else 300
    all_matches = get_and_filter_data(
        ["全品項"], target_stores, lat=user_lat, lng=user_lng, radius_meters=radius
    )

    if len(all_matches) > 0:
        random_pick = random.choice(all_matches)
        reply_msg = (
            "既然不知道吃什麼，那今天就決定是你了！\n"
            f"👉 【 {random_pick['name']} 】\n\n"
            f"📍 門市：{random_pick['store']}\n"
            f"📦 庫存：剩 {random_pick['qty']} 個\n"
            "趕快出發吧！"
        )
    else:
        reply_msg = "目標門市的友善食光都被搶光了😭"

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_instant_query(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng):
    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
        return

    if not wishlist:
        reply_with_menu_simple(
            event.reply_token,
            "⚠️ 您的願望清單目前是空的喔！請先點擊下方飲食主題，或輸入「新增 品項」（例如：新增 泡芙）再查詢。",
            wishlist,
        )
        return

    update_user_data(user_id, is_paused=False)
    radius = None if target_stores else 300
    matches = get_and_filter_data(
        wishlist, target_stores, lat=user_lat, lng=user_lng, radius_meters=radius
    )

    query_mode = "預設門市" if target_stores else "附近300公尺"
    store_count = len(set(i["store"] for i in matches))
    product_count = len(matches)
    intro = (
        f"🔍 查詢完畢（{query_mode}）："
        f"在 {store_count} 間店中找到 {product_count} 項商品。"
    )
    reply_with_store_carousel(event.reply_token, intro, matches, wishlist)


def cmd_query_single_store(event, user_id, target_store_name, wishlist, target_stores, user_lat, user_lng):
    if not target_store_name:
        reply_msg = "⚠️ 請指定要查詢的門市名稱喔！"
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
        return

    norm_query = normalize_store_name(target_store_name)
    query_stores = [
        s for s in target_stores
        if norm_query and (norm_query in normalize_store_name(parse_store_entry(s)[0]) or normalize_store_name(parse_store_entry(s)[0]) in norm_query)
    ]
    if not query_stores:
        if user_lat is not None and user_lng is not None:
            query_stores = [f"{target_store_name}|{user_lat}|{user_lng}"]
        else:
            reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
            return

    effective_wishlist = wishlist if wishlist else ["全品項"]
    store_matches = get_and_filter_data(effective_wishlist, query_stores, lat=user_lat, lng=user_lng)
    exact_matches = [
        m for m in store_matches
        if norm_query and (norm_query in normalize_store_name(m["store"]) or normalize_store_name(m["store"]) in norm_query)
    ]

    if exact_matches:
        actual_name = exact_matches[0]["store"]
        lines = [
            f"🏪 【{actual_name}】",
            f"符合條件共 {len(exact_matches)} 項商品：\n",
        ]
        for idx, it in enumerate(exact_matches, 1):
            qty_badge = f"🔥剩{it['qty']}個" if it["qty"] == 1 else f"剩{it['qty']}個"
            lines.append(f"{idx}. {it['name']}（{qty_badge}）")
        reply_msg = "\n".join(lines)
    else:
        reply_msg = (
            f"😢 【{target_store_name}】目前沒有符合條件的友善食光商品"
            "（可能剛被搶光囉）。"
        )

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_pause(event, user_id):
    wishlist = get_user_data(user_id)[0]
    update_user_data(user_id, is_paused=True)
    reply_msg = (
        "🍽️ 收到！已保留您的願望清單與門市設定，機器人暫時休息中。\n"
        "⏳ 將於下一個用餐時間自動喚醒，或隨時點擊【立即查詢】手動喚醒！"
    )
    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_clear_wishlist(event, user_id):
    update_user_data(user_id, wishlist=[], last_signature="")
    reply_msg = "🗑️ 已為您清空願望清單！目前清單內沒有任何品項。"
    reply_with_menu_simple(event.reply_token, reply_msg, [])


def cmd_show_status(event, user_id):
    wishlist, target_stores, is_paused, _, lat, lng = get_user_data(user_id)
    status_text = "💤 【休息中】" if is_paused else "⚡ 【監控中】"
    loc_status = "已定位" if (lat is not None and lng is not None) else "尚未傳送定位"
    clean_stores = format_store_names(target_stores)
    store_list_display = clean_stores if clean_stores else f"尚未綁定（{loc_status}）"
    reply_msg = (
        f"📋 個人狀態：{status_text}\n\n"
        f"🍽️ 您的願望清單：\n{format_wishlist_display(wishlist)}\n\n"
        f"📍 您的鎖定門市：\n{store_list_display}"
    )
    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_help(event, wishlist):
    help_text = (
        "📖 【全家友善食光機器人 指令總覽】\n"
        "• 傳送【GPS 位置資訊】：搜尋周圍 300m 門市\n"
        "• 【設為預設】：將剛定位到的周邊門市加入監控\n"
        "• 【新增門市 店名】/【移除門市 店名】：管理鎖定分店\n"
        "• 【新增 品項】/【刪除 品項】/【清空清單】：自訂想吃的食物\n"
        "• 【立即查詢】：馬上檢查庫存並恢復監控\n"
        "• 【隨機推薦】：不知道吃什麼時幫你抽一樣\n"
        "• 【查詢門市 店名】：展開單一分店完整清單\n"
        "• 【目前清單】/【吃飽了】：查看設定或暫停推播\n"
        "• 點擊下方按鈕可直接切換六大飲食主題！"
    )
    reply_with_menu_simple(event.reply_token, help_text, wishlist)


def cmd_add_wishlist(event, user_id, raw_items, wishlist):
    items = [x.strip() for x in raw_items.replace("、", ",").replace(" ", ",").split(",") if x.strip()]
    if not items:
        reply_with_menu_simple(event.reply_token, "⚠️ 請輸入想新增的商品關鍵字，例如：新增 泡芙", wishlist)
        return
    base = [] if wishlist == ["全品項"] else list(wishlist)
    for it in items:
        if it not in base:
            base.append(it)
    update_user_data(user_id, wishlist=base, is_paused=False, last_signature="")
    reply_with_menu_simple(
        event.reply_token,
        f"✅ 已加入願望清單：{', '.join(items)}\n目前清單：{format_wishlist_display(base)}",
        base,
    )


def cmd_remove_wishlist(event, user_id, raw_items, wishlist):
    targets = [x.strip() for x in raw_items.replace("、", ",").replace(" ", ",").split(",") if x.strip()]
    if not targets:
        reply_with_menu_simple(event.reply_token, "⚠️ 請輸入要移除的關鍵字，例如：刪除 泡芙", wishlist)
        return
    new_list = [w for w in wishlist if w not in targets]
    if len(new_list) == len(wishlist):
        reply_with_menu_simple(event.reply_token, f"⚠️ 願望清單中找不到「{', '.join(targets)}」喔！", wishlist)
        return
    update_user_data(user_id, wishlist=new_list, last_signature="")
    reply_with_menu_simple(
        event.reply_token,
        f"🗑️ 已更新願望清單！目前清單：{format_wishlist_display(new_list)}",
        new_list,
    )


def cmd_set_default_stores(event, user_id, wishlist):
    cached = latest_nearby_stores_map.get(user_id) or []
    if not cached:
        reply_with_menu_simple(
            event.reply_token,
            "⚠️ 找不到最近的定位紀錄，請先傳送【位置資訊】再輸入「設為預設」喔！",
            wishlist,
        )
        return
    update_user_data(user_id, target_stores=cached, is_paused=False, last_signature="")
    names = ", ".join(format_store_names(cached))
    reply_with_menu_simple(event.reply_token, f"📌 已將以下周邊門市設為預設監控：\n{names}", wishlist)


def cmd_add_store(event, user_id, store_name, wishlist, target_stores, user_lat, user_lng):
    clean = store_name.strip()
    if not clean:
        reply_with_menu_simple(event.reply_token, "⚠️ 請輸入門市名稱，例如：新增門市 台大店", wishlist)
        return
    if not clean.endswith("店"):
        clean = f"{clean}店"

    s_lat, s_lng = geocode_store_name(clean)
    if s_lat is None or s_lng is None:
        s_lat, s_lng = user_lat, user_lng

    if s_lat is None or s_lng is None:
        reply_with_menu_simple(
            event.reply_token,
            f"⚠️ 找不到「{clean}」的座標，請先傳送一次【位置資訊】後再新增該門市！",
            wishlist,
        )
        return

    norm_clean = normalize_store_name(clean)
    entry = f"{clean}|{s_lat}|{s_lng}"
    updated = [
        s for s in target_stores
        if normalize_store_name(format_store_names([s])[0]) != norm_clean
    ] + [entry]
    update_user_data(user_id, target_stores=updated, is_paused=False, last_signature="")
    names = ", ".join(format_store_names(updated))
    reply_with_menu_simple(event.reply_token, f"✅ 已新增鎖定門市【{clean}】！\n目前預設門市：{names}", wishlist)


def cmd_remove_store(event, user_id, store_name, wishlist, target_stores):
    clean = store_name.strip()
    if not clean:
        reply_with_menu_simple(event.reply_token, "⚠️ 請輸入要移除的門市名稱，例如：移除門市 台大店", wishlist)
        return
    norm_clean = normalize_store_name(clean)
    updated = [
        s for s in target_stores
        if not norm_clean or norm_clean not in normalize_store_name(format_store_names([s])[0])
    ]
    if len(updated) == len(target_stores):
        reply_with_menu_simple(event.reply_token, f"⚠️ 預設清單中找不到包含「{clean}」的門市。", wishlist)
        return
    update_user_data(user_id, target_stores=updated, last_signature="")
    names = ", ".join(format_store_names(updated)) if updated else "（已清空）"
    reply_with_menu_simple(event.reply_token, f"🗑️ 已移除門市！目前預設門市：{names}", wishlist)


def handle_text_command(event, text):
    user_id = event.source.user_id
    wishlist, target_stores, is_paused, _, user_lat, user_lng = get_user_data(user_id)
    cmd = text.strip()

    if cmd in THEMES:
        cmd_switch_theme(event, user_id, cmd, target_stores, user_lat, user_lng)
        return

    exact_handlers = {
        "立即查詢": lambda: cmd_instant_query(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng),
        "查詢": lambda: cmd_instant_query(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng),
        "隨機推薦": lambda: cmd_random_pick(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng),
        "隨便": lambda: cmd_random_pick(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng),
        "吃什麼": lambda: cmd_random_pick(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng),
        "目前清單": lambda: cmd_show_status(event, user_id),
        "清單": lambda: cmd_show_status(event, user_id),
        "吃飽了": lambda: cmd_pause(event, user_id),
        "我吃飽了": lambda: cmd_pause(event, user_id),
        "清空清單": lambda: cmd_clear_wishlist(event, user_id),
        "設為預設": lambda: cmd_set_default_stores(event, user_id, wishlist),
        "使用說明": lambda: cmd_help(event, wishlist),
        "指令": lambda: cmd_help(event, wishlist),
        "幫助": lambda: cmd_help(event, wishlist),
        "help": lambda: cmd_help(event, wishlist),
        "查詢門市": lambda: cmd_query_single_store(event, user_id, "", wishlist, target_stores, user_lat, user_lng),
        "新增門市": lambda: cmd_add_store(event, user_id, "", wishlist, target_stores, user_lat, user_lng),
        "移除門市": lambda: cmd_remove_store(event, user_id, "", wishlist, target_stores),
        "刪除門市": lambda: cmd_remove_store(event, user_id, "", wishlist, target_stores),
        "新增": lambda: cmd_add_wishlist(event, user_id, "", wishlist),
        "刪除": lambda: cmd_remove_wishlist(event, user_id, "", wishlist),
        "移除": lambda: cmd_remove_wishlist(event, user_id, "", wishlist),
    }

    if cmd in exact_handlers:
        exact_handlers[cmd]()
        return

    prefix_rules = [
        (("查詢門市 ", "查詢門市：", "單店查詢 "), lambda arg: cmd_query_single_store(event, user_id, arg, wishlist, target_stores, user_lat, user_lng)),
        (("新增門市 ", "新增門市："), lambda arg: cmd_add_store(event, user_id, arg, wishlist, target_stores, user_lat, user_lng)),
        (("移除門市 ", "刪除門市 ", "移除門市：", "刪除門市："), lambda arg: cmd_remove_store(event, user_id, arg, wishlist, target_stores)),
        (("新增 ", "想吃 ", "新增："), lambda arg: cmd_add_wishlist(event, user_id, arg, wishlist)),
        (("刪除 ", "移除 ", "刪除："), lambda arg: cmd_remove_wishlist(event, user_id, arg, wishlist)),
    ]

    for prefixes, handler_fn in prefix_rules:
        for p in prefixes:
            if cmd.startswith(p):
                handler_fn(cmd[len(p):].strip())
                return

    reply_with_menu_simple(
        event.reply_token,
        f"🤔 看不懂「{cmd}」喔！\n輸入「使用說明」查看所有指令，或直接點擊下方按鈕切換飲食主題：",
        wishlist,
    )


if handler is not None:
    @handler.add(MessageEvent, message=TextMessage)
    def on_text_message(event):
        handle_text_command(event, event.message.text)


@app.route("/callback", methods=["POST"])
def callback():
    if handler is None:
        abort(503, description="LINE_CHANNEL_SECRET 尚未設定")
    signature = request.headers.get("X-Line-Signature")
    if not signature:
        abort(400)
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return "OK"


def check_auth(username, password):
    return bool(
        ADMIN_PASS
        and hmac.compare_digest((username or "").encode(), ADMIN_USER.encode())
        and hmac.compare_digest((password or "").encode(), ADMIN_PASS.encode())
    )


def authenticate():
    return Response(
        "請輸入管理員帳號密碼以存取後台。\n",
        401,
        {"WWW-Authenticate": 'Basic realm="Login Required"'},
    )


def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.authorization
        if not auth or not check_auth(auth.username, auth.password):
            return authenticate()
        return f(*args, **kwargs)
    return decorated


@app.route("/admin", methods=["GET"])
@requires_auth
def admin_dashboard():
    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, wishlist, target_stores, is_paused FROM users")
        users = cursor.fetchall()
    html = "<h2>🤖 全家友善食光機器人 - 加密管理後台</h2>"
    html += f"<p>目前總使用者人數：{len(users)} 人</p>"
    html += "<table border='1' cellpadding='8' cellspacing='0'>"
    html += "<tr><th>User ID (使用者代號)</th><th>願望清單</th><th>預設門市</th><th>狀態</th></tr>"
    for u in users:
        status = "💤 休息中" if u[3] == 1 else "⚡ 監控中"
        raw_stores = [s.strip() for s in u[2].split(",") if s.strip()] if u[2] else []
        clean_stores = ", ".join(format_store_names(raw_stores))
        html += (
            f"<tr><td>{escape(str(u[0]))}</td>"
            f"<td>{escape(str(u[1] or ''))}</td>"
            f"<td>{escape(clean_stores)}</td>"
            f"<td>{status}</td></tr>"
        )
    html += "</table>"
    return html


if __name__ == "__main__":
    init_db()

    scheduler_thread = threading.Thread(target=run_scheduler, daemon=True)
    scheduler_thread.start()

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "3000"))
    print(f"🚀 全家友善食光機器人啟動於 http://{host}:{port}")
    app.run(host=host, port=port)
