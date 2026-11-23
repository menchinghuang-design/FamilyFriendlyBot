import os
import sqlite3
import math
import time
import random
import threading
import requests
import schedule
from functools import wraps
from flask import Flask, request, abort, Response
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError, LineBotApiError
from linebot.models import *

# ================= 1. 基本設定(個資部分先拿掉) =================
#初始化 Flask 網頁伺服器（用於接收 LINE Webhook 與提供管理後台）
app = Flask(__name__)
LINE_CHANNEL_ACCESS_TOKEN = "token"
LINE_CHANNEL_SECRET = "secret"

#LINE Developers 金鑰與管理員帳密
line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)
ADMIN_USER = '帳號'
ADMIN_PASS = '密碼'

#推播額度保護白名單：若只想讓特定測試人員接收「主動推播」以節省每月 200 則額度，可填入 User ID
#留空 [] 則代表對所有未暫停的使用者開放主動推播
VIP_USERS = []

#強制綁定 bot.py 所在的絕對路徑，避免背景執行或切換目錄時找不到資料庫或權限不足
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'bot_users.db')

#內建四大飲食主題與對應的篩選關鍵字
THEMES = {
    "螞蟻人": ["蛋糕", "泡芙", "布丁", "土司", "麵包", "貝果", "可頌", "鬆餅", "蛋塔", "巴斯克"],
    "健康寶寶": ["沙拉", "地瓜", "雞胸肉", "水煮", "健康", "豆漿", "燕麥"],
    "微波懶人": ["便當", "義大利麵", "炒飯", "燴飯", "拉麵", "微波", "焗烤"],
    "雜食動物": ["全品項"]
}

THEME_BUTTON_STYLES = {
    "螞蟻人": {"label": "🍰 螞蟻人", "color": "#ff9900"},
    "健康寶寶": {"label": "🥗 健康寶寶", "color": "#1DB446"},
    "微波懶人": {"label": "🍱 微波懶人", "color": "#00a9ff"},
    "雜食動物": {"label": "🐷 雜食動物", "color": "#888888"}
}

#預設說明書長字串（集中放在上面，避免把後面的指令邏輯切斷）
HELP_MESSAGE = (
    "嗨！歡迎使用全家友善食光機器人\n"
    "我可以幫你自動監控周邊門市的即時折扣品項，幫你準時撿便宜！\n\n"
    "你可以隨時對我輸入以下指令來管理清單：\n\n"
    "螞蟻人 / 健康寶寶 / 微波懶人 / 雜食動物 \n"
    "➡️ 可直接切換主題\n\n"
    "新增 / 移除 [品項/關鍵字]\n"
    "➡️ 例如：新增 培根蛋沙拉三明治\n\n"
    "清空清單\n"
    "➡️ 將願望清單全部清空\n\n"
    "新增門市 / 移除門市 [店名]\n"
    "➡️ 例如：新增門市 台中汝川店（支援跨縣市多店同時監控！）\n\n"
    "吃飽了\n"
    "➡️ 保留清單，暫停推播至下個飯點\n\n"
    "目前清單\n"
    "➡️ 查看您的專屬清單與狀態\n\n"
    "立即查詢\n"
    "➡️ 馬上強制掃描一次庫存\n\n"
    "隨便\n"
    "➡️ 隨機幫你挑選品項\n\n"
    "📍 按左下加號傳送 LINE 定位可獨立查詢 300m 內門市，滿意可打【設為預設】！\n\n"
    "⚡ 系統也會在每天黃金時段自動幫你緊盯庫存，有新上架或剩最後 1 個就會立刻發送推播通知你喔！"
)

#記憶體暫存字典：記錄每位使用者最近一次傳送定位時，300 公尺內偵測到的門市資訊
#格式：{ user_id: ["店名|緯度|經度", ...] }，供後續輸入「設為預設」時寫入資料庫
latest_nearby_stores_map = {}


# ================= 2. SQLite 資料庫管理函式 =================
def get_db_connection():
    #統一建立 SQLite 資料庫連線（絕對路徑 + timeout=30.0 避免多執行緒同時讀寫時鎖死）
    conn = sqlite3.connect(DB_PATH, timeout=30.0, check_same_thread=False)
    return conn


def init_db():
    #初始化資料庫與 users 資料表（若已存在則保留舊資料不覆蓋）
    with get_db_connection() as conn:
        #conn是連線物件;cursor用來操作
        cursor = conn.cursor()
        #資料庫內容:
        #- is_paused 是否暫停監控(0是監控中, 1是暫停)
        #- last_signature 上次推播的特徵碼，用來比對決定是否再推播
        #- lat, lng 經緯度
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                wishlist TEXT,
                target_stores TEXT,
                is_paused INTEGER,
                last_signature TEXT,
                lat REAL,
                lng REAL
            )
        ''')
        #向下相容舊版資料庫：若缺少 lat / lng 欄位則自動補上
        try:
            cursor.execute('ALTER TABLE users ADD COLUMN lat REAL')
            cursor.execute('ALTER TABLE users ADD COLUMN lng REAL')
        except sqlite3.OperationalError:
            pass
        conn.commit()


def get_user_data(user_id):
    #讀取指定使用者的個人設定；若為首次互動的新使用者，自動建立預設資料列
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT wishlist, target_stores, is_paused, last_signature, lat, lng FROM users WHERE user_id = ?', (user_id,))
        #回傳成Tuple，若無資料(新使用者)回傳成NONE
        row = cursor.fetchone()

        #判斷是否回傳NONE
        if not row:
            #新使用者預設值（座標先設 None，等傳送定位或新增門市再寫入）
            default_wishlist, default_stores, default_paused, default_sig = "", "", 0, ""
            default_lat, default_lng = None, None
            cursor.execute('''
                INSERT INTO users (user_id, wishlist, target_stores, is_paused, last_signature, lat, lng)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (user_id, default_wishlist, default_stores, default_paused, default_sig, default_lat, default_lng))
            #存檔
            conn.commit()
            wishlist, target_stores, is_paused, last_signature, lat, lng = (
                default_wishlist, default_stores, default_paused, default_sig, default_lat, default_lng
            )
        else:
            wishlist, target_stores, is_paused, last_signature, lat, lng = row

    #將資料庫內的逗號分隔字串還原為 Python list
    wish_list = [w.strip() for w in wishlist.split(',')] if wishlist else []
    store_list = [s.strip() for s in target_stores.split(',')] if target_stores else []
    return wish_list, store_list, bool(is_paused), last_signature, lat, lng


def update_user_data(user_id, wishlist=None, target_stores=None, is_paused=None, last_signature=None, lat=None, lng=None):
    #先抓出目前的舊資料（None 代表這次不修改該欄位，直接沿用舊值）
    cw, cs, cp, csig, clat, clng = get_user_data(user_id)

    #整理要更新的資料並轉成資料庫格式
    new_wish = ','.join(wishlist) if wishlist is not None else ','.join(cw)
    new_stores = ','.join(target_stores) if target_stores is not None else ','.join(cs)
    new_paused = int(is_paused) if is_paused is not None else int(cp)
    new_sig = last_signature if last_signature is not None else csig
    new_lat = lat if lat is not None else clat
    new_lng = lng if lng is not None else clng

    #存入資料庫
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE users
            SET wishlist = ?, target_stores = ?, is_paused = ?, last_signature = ?, lat = ?, lng = ?
            WHERE user_id = ?
        ''', (new_wish, new_stores, new_paused, new_sig, new_lat, new_lng, user_id))
        conn.commit()


# ================= 3. 空間運算 =================
def needs_location_setup(target_stores, lat, lng):
    #檢查使用者是否『尚未綁定任何預設門市』且『也未傳送過 GPS 定位座標』
    return (not target_stores) and (lat is None or lng is None)


def get_location_guide_text(prefix_msg=""):
    #若沒有地理資料則發送門市設定引導提示
    guide = (
        "📍 您尚未設定查詢位置或預設門市喔！\n\n"
        "請任選一種方式完成設定：\n"
        "1️⃣ 點擊左下角「＋」傳送您的【LINE 定位】（自動搜尋 300 公尺內全家）\n"
        "2️⃣ 直接輸入【新增門市 店名】（例如：新增門市 台一宿舍店）"
    )
    return f"{prefix_msg}\n\n{guide}" if prefix_msg else guide


def parse_store_entry(entry_str, default_lat=None, default_lng=None):
    #將 '店名|lat|lng' 拆解為 (店名, 緯度, 經度)，並向下相容無座標的純店名格式
    parts = entry_str.split('|')
    if len(parts) == 3:
        try:
            return parts[0], float(parts[1]), float(parts[2])
        except ValueError:
            pass
    return entry_str, default_lat, default_lng


def format_store_names(target_stores):
    #從包含座標的門市字串清單中，留下乾淨的純店名清單供介面顯示
    return [parse_store_entry(s)[0] for s in target_stores]


def calculate_distance(lat1, lon1, lat2, lon2):
    #使用 Haversine 公式計算地球表面兩組經緯度之間的直線距離（單位：公尺）
    R = 6371000  #地球平均半徑（公尺）
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2.0) ** 2 + \
        math.cos(phi1) * math.cos(phi2) * \
        math.sin(delta_lambda / 2.0) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


# ================= 4. 爬蟲 =================
def fetch_family_stores(lat, lng, timeout=20):
    #共用函式：向全家官方 API 發送座標請求，取得周邊門市與庫存 JSON
    url = "https://stamp.family.com.tw/api/maps/MapProductInfo"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/json"
    }
    payload = {
        "OldPKeys": [],
        "PostInfo": "",
        "Latitude": lat,
        "Longitude": lng,
        "ProjectCode": "202106302"
    }
    try:
        #timeout避免請求卡死
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if response.status_code == 200:
            return response.json().get('data', [])
    except Exception as e:
        print(f"全家 API 請求發生錯誤: {e}")
    return []


def get_and_filter_data(wishlist, target_stores, lat=None, lng=None, radius_meters=None):
    #若既沒有鎖定門市、個人定位座標也還是 None，直接安全返回空結果
    if needs_location_setup(target_stores, lat, lng):
        return []

    search_points = []      #存放需要向全家 API 發送請求的中心座標點
    pure_target_names = []  #存放純店名關鍵字

    if radius_meters is not None or not target_stores:
        #定位模式或尚未設定預設門市時，直接以使用者當前座標為中心查詢
        if lat is not None and lng is not None:
            search_points.append((lat, lng))
    else:
        #跨縣市多店監控模式：彙整所有鎖定門市的座標，距離超過 3 公里才新增查詢點以減少請求次數
        for s_entry in target_stores:
            s_name, s_lat, s_lng = parse_store_entry(s_entry, lat, lng)
            pure_target_names.append(s_name)
            if s_lat is not None and s_lng is not None:
                if not any(calculate_distance(s_lat, s_lng, plat, plng) < 3000 for plat, plng in search_points):
                    search_points.append((s_lat, s_lng))

    found_items = []
    for q_lat, q_lng in search_points:
        #向全家 API 抓回該座標周邊門市資料
        for store in fetch_family_stores(q_lat, q_lng):
            store_name = store.get('name', '')
            store_lat = store.get('latitude')
            store_lng = store.get('longitude')

            #條件 1：半徑過濾（用於 GPS 定位即時查詢）
            if radius_meters is not None and store_lat and store_lng:
                distance = calculate_distance(q_lat, q_lng, float(store_lat), float(store_lng))
                if distance > radius_meters:
                    continue
            #條件 2：鎖定門市店名關鍵字過濾
            elif radius_meters is None:
                if pure_target_names and not any(keyword in store_name for keyword in pure_target_names):
                    continue

            #遍歷該門市底下的分類與商品
            for info in store.get('info', []):
                for category in info.get('categories', []):
                    for product in category.get('products', []):
                        prod_name = product.get('name', '')
                        qty = product.get('qty', 0)

                        #符合「全品項」或任一願望關鍵字，且庫存大於 0
                        if ("全品項" in wishlist or any(wish in prod_name for wish in wishlist)) and qty > 0:
                            item_info = {"store": store_name, "name": prod_name, "qty": qty}
                            if item_info not in found_items:
                                found_items.append(item_info)

    return found_items


# ================= 5. 判斷是否需要推播 =================
def generate_signature(matches):
    #將庫存轉為特徵碼 '店名:品名:是否剩1個(1或0)'，數量 > 1 皆記為 0，避免一般售出重複推播
    state_list = []
    for i in matches:
        is_last_one = "1" if i['qty'] == 1 else "0"
        state_list.append(f"{i['store']}:{i['name']}:{is_last_one}")
    return "_".join(sorted(list(set(state_list))))


def should_trigger_push(matches, last_signature):
    #省額度推播決策：只有「全新折扣品項上架」或「商品掉到剩最後 1 個」才回傳 True 推播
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
        is_last_one = "1" if i['qty'] == 1 else "0"

        if key not in old_map:
            return True
        if old_map[key] == "0" and is_last_one == "1":
            return True

    return False


def format_qty(qty):
    #依據剩餘庫存數量回傳對應的顯示文字與警示色碼
    if qty == 1:
        return "🔥 剩 1 個", "#ff5555"  #紅色
    elif qty in [2, 3]:
        return f"剩 {qty} 個", "#ff9900"    #橘色
    else:
        return f"剩 {qty} 個", "#1DB446"    #綠色


# ================= 6. 快捷面板與卡片組裝 =================
def get_other_themes(user_wishlist):
    #比對使用者目前的願望清單，回傳『除了自己當前主題以外』的其他主題名稱清單
    current_theme = None
    user_set = set(user_wishlist)

    for theme_name, items in THEMES.items():
        if user_set == set(items):
            current_theme = theme_name
            break

    return [t for t in THEMES.keys() if t != current_theme]


def build_store_bubble(store_name, items, header_label="🏠 友善食光分店"):
    #共用卡片組裝函式：建立單一門市的 Flex 卡片（顯示前 5 項＋查看本店全部按鈕）
    item_contents = []
    for it in items[:5]:
        qty_text, qty_color = format_qty(it['qty'])
        item_contents.append(
            BoxComponent(
                layout='baseline',
                spacing='sm',
                contents=[
                    TextComponent(text=it['name'], wrap=True, size='sm', flex=4, color='#333333'),
                    TextComponent(text=qty_text, wrap=True, size='sm', flex=2, color=qty_color, weight='bold', align='end')
                ]
            )
        )

    #若該店超過 5 項商品，顯示剩餘筆數提示
    if len(items) > 5:
        item_contents.append(
            TextComponent(
                text=f"...還有 {len(items) - 5} 項商品",
                size='xs',
                color='#888888',
                margin='sm'
            )
        )

    return BubbleContainer(
        body=BoxComponent(
            layout='vertical',
            contents=[
                TextComponent(text=header_label, weight='bold', color='#1DB446', size='sm'),
                TextComponent(text=store_name, weight='bold', size='lg', wrap=True, margin='sm'),
                BoxComponent(
                    layout='vertical',
                    margin='md',
                    spacing='sm',
                    contents=item_contents
                )
            ]
        ),
        footer=BoxComponent(
            layout='vertical',
            spacing='sm',
            contents=[
                ButtonComponent(
                    action=MessageAction(
                        label=f'📋 查看本店全部 ({len(items)}項)',
                        text=f'查詢門市 {store_name}'
                    ),
                    style='primary',
                    color='#1DB446',
                    height='sm'
                )
            ]
        )
    )


def reply_with_store_carousel(reply_token, intro_text, matches, user_wishlist):
    #回覆店家庫存輪播卡片，並在最後一張固定放「切換飲食主題」快捷選單
    store_map = {}
    for item in matches:
        s_name = item['store']
        if s_name not in store_map:
            store_map[s_name] = []
        store_map[s_name].append(item)

    #LINE Carousel 最多支援 10 張卡片，保留最後 1 張給主題選單，故最多列 8 間店
    bubbles = [build_store_bubble(s_name, items) for s_name, items in list(store_map.items())[:8]]

    #若完全沒有符合的商品，顯示空白結果提示卡片
    if not bubbles:
        empty_bubble = BubbleContainer(
            body=BoxComponent(
                layout='vertical',
                contents=[
                    TextComponent(text="🔍 查詢結果", weight='bold', color='#aaaaaa', size='sm'),
                    TextComponent(text="目前範圍內無符合商品", weight='bold', size='md', wrap=True, margin='lg'),
                ]
            )
        )
        bubbles.append(empty_bubble)

    #製作最後一張「切換飲食主題」功能卡片
    other_themes = get_other_themes(user_wishlist)
    theme_buttons = []
    for t_name in other_themes:
        style_info = THEME_BUTTON_STYLES[t_name]
        theme_buttons.append(
            ButtonComponent(
                action=MessageAction(label=style_info["label"], text=t_name),
                style='primary',
                color=style_info["color"],
                height='sm'
            )
        )

    menu_bubble = BubbleContainer(
        body=BoxComponent(
            layout='vertical',
            contents=[
                TextComponent(text="🎨 切換飲食主題", weight='bold', color='#00a9ff', size='sm'),
                TextComponent(text="換個口味看看？", weight='bold', size='lg', margin='sm', wrap=True),
                TextComponent(text="點擊下方按鈕直接套用其他主題清單", size='sm', color='#666666', margin='sm', wrap=True)
            ]
        ),
        footer=BoxComponent(
            layout='vertical',
            spacing='sm',
            contents=theme_buttons
        )
    )
    bubbles.append(menu_bubble)

    carousel = CarouselContainer(contents=bubbles)
    flex_message = FlexSendMessage(alt_text=intro_text, contents=carousel)
    line_bot_api.reply_message(reply_token, [TextSendMessage(text=intro_text), flex_message])


def reply_with_menu_simple(reply_token, text_content, user_wishlist):
    #回覆純文字訊息並附帶『切換飲食主題』按鈕範本
    other_themes = get_other_themes(user_wishlist)
    template_actions = [
        MessageAction(label=THEME_BUTTON_STYLES[t_name]["label"], text=t_name)
        for t_name in other_themes
    ]

    buttons_template = ButtonsTemplate(
        title="🎨 切換飲食主題",
        text="想換個口味嗎？點擊直接套用：",
        actions=template_actions
    )
    template_message = TemplateSendMessage(alt_text="切換主題選單", template=buttons_template)
    line_bot_api.reply_message(reply_token, [TextSendMessage(text=text_content), template_message])


# ================= 7. 排程與自動推播 =================
def sniper_job_for_all_users():
    #背景定時掃描任務：巡檢所有未暫停的使用者清單，偵測到關鍵庫存變動時發送 LINE 卡片推播
    print(f"[{time.strftime('%H:%M:%S')}] 啟動多人全家友善食光掃描...")

    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT user_id, wishlist, target_stores, is_paused, last_signature, lat, lng FROM users')
            users = cursor.fetchall()
    except Exception as e:
        print(f"排程讀取資料庫失敗: {e}")
        return

    for user_id, wishlist_str, target_stores_str, is_paused, last_signature, lat, lng in users:
        try:
            #略過休息中、願望清單為空的使用者
            if is_paused or not wishlist_str:
                continue
            #若有設定 VIP 白名單，則非名單內使用者不發送主動推播
            if VIP_USERS and user_id not in VIP_USERS:
                continue

            wishlist = [w.strip() for w in wishlist_str.split(',')] if wishlist_str else []
            target_stores = [s.strip() for s in target_stores_str.split(',')] if target_stores_str else []

            #若該使用者尚未設定門市也未傳過定位，直接略過不浪費 API 請求
            if needs_location_setup(target_stores, lat, lng):
                continue

            #加入 1~3 秒隨機延遲，避免短時間高頻率請求
            time.sleep(random.uniform(1, 3))

            matches = get_and_filter_data(wishlist, target_stores, lat=lat, lng=lng)
            if not matches:
                if last_signature != "":
                    update_user_data(user_id, last_signature="")
                continue

            current_signature = generate_signature(matches)
            if current_signature == last_signature:
                continue

            #省額度攔截：無新品上架且無商品掉到剩 1 個時，只靜默更新資料庫，不發送推播
            if not should_trigger_push(matches, last_signature):
                update_user_data(user_id, last_signature=current_signature)
                print(f"[{user_id}] 僅部分商品售出/下架，靜默更新不推播。")
                continue

            #依門市名稱將符合的商品分組並組裝卡片
            store_map = {}
            for item in matches:
                s_name = item['store']
                if s_name not in store_map:
                    store_map[s_name] = []
                store_map[s_name].append(item)

            bubbles = [
                build_store_bubble(s_name, items, header_label="🏠 全家便利商店")
                for s_name, items in list(store_map.items())[:9]
            ]

            carousel = CarouselContainer(contents=bubbles)
            flex_message = FlexSendMessage(alt_text="🚨 發現目標商品上架或即將完售！", contents=carousel)
            line_bot_api.push_message(user_id, flex_message)
            update_user_data(user_id, last_signature=current_signature)
            print(f"已成功推播庫存變動給使用者: {user_id}")

        except LineBotApiError as e:
            #攔截 HTTP 429 錯誤：當 LINE 本月 200 則免費主動推播額度用盡時，直接中止本輪掃描
            if e.status_code == 429:
                print("⚠️ LINE 本月免費推播額度已達上限 (429)，自動中止本次排程推播。")
                break
            print(f"LINE API 推播給 {user_id} 發生錯誤: {e}")
        except Exception as e:
            print(f"處理或推播給 {user_id} 發生錯誤: {e}")


def reset_meal_status_for_all():
    #定時重置函式：於每日午、晚餐打折前自動解除全體使用者的『吃飽了』暫停狀態
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('UPDATE users SET is_paused = 0')
            conn.commit()
        print(f"[{time.strftime('%H:%M:%S')}] ⏰ 已到達用餐時間，全體使用者解除休息狀態！")
    except Exception as e:
        print(f"重置用餐狀態失敗: {e}")


def run_scheduler():
    #每日飯點前自動喚醒（上午友善食光 10:00 開始、晚間友善食光 17:00 開始）
    schedule.every().day.at("10:00").do(reset_meal_status_for_all)
    schedule.every().day.at("16:55").do(reset_meal_status_for_all)

    #黃金時段定點掃描（午餐 3 次 ＋ 晚餐 4 次）
    for scan_time in ["11:00", "12:00", "13:00", "17:00", "18:00", "19:00", "20:00"]:
        schedule.every().day.at(scan_time).do(sniper_job_for_all_users)

    while True:
        try:
            schedule.run_pending()
        except Exception as e:
            #攔截任何排程內部例外，確保背景執行緒永不崩潰中止
            print(f"排程執行發生例外錯誤 (已攔截，執行緒繼續運作): {e}")
        time.sleep(1)


# ================= 8. 各指令對應處理函式 =================
def cmd_switch_theme(event, user_id, theme_name, target_stores, user_lat, user_lng):
    #切換飲食主題
    wishlist = list(THEMES[theme_name])
    update_user_data(user_id, wishlist=wishlist, is_paused=False, last_signature="")

    #若尚未設定任何位置或門市，先存好主題並引導設定地點
    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_msg = get_location_guide_text(f"🎉 已為您切換至【{theme_name}】主題！")
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
        return

    matches = get_and_filter_data(wishlist, target_stores, lat=user_lat, lng=user_lng)
    intro_text = f"🎉 已切換至【{theme_name}】主題！\n🔍 即時查詢結果：找到 {len(matches)} 項商品。"
    reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)


def cmd_pause(event, user_id, wishlist, *_):
    #暫停推播（吃飽了）
    update_user_data(user_id, is_paused=True)
    reply_msg = (
        "🍽️ 收到！已保留您的願望清單與門市設定，機器人暫時休息中。\n"
        "⏳ 將於下一個用餐時間自動喚醒，或隨時點擊【立即查詢】手動喚醒！"
    )
    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_clear_wishlist(event, user_id, *_):
    #清空願望清單
    update_user_data(user_id, wishlist=[], last_signature="")
    reply_msg = "🗑️ 已為您清空願望清單！目前清單內沒有任何品項。"
    reply_with_menu_simple(event.reply_token, reply_msg, [])


def cmd_random_pick(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng):
    #隨機幫選食物（隨便 / 我不挑食）
    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
        return

    radius = None if target_stores else 300
    all_matches = get_and_filter_data(["全品項"], target_stores, lat=user_lat, lng=user_lng, radius_meters=radius)

    if len(all_matches) > 0:
        random_pick = random.choice(all_matches)
        reply_msg = (
            f"既然不知道吃什麼，那今天就決定是你了！\n"
            f"👉 【 {random_pick['name']} 】\n\n"
            f"📍 門市：{random_pick['store']}\n"
            f"📦 庫存：剩 {random_pick['qty']} 個\n"
            f"趕快出發吧！"
        )
    else:
        reply_msg = "目標門市的友善食光都被搶光了😭"

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_set_default_stores(event, user_id, wishlist, *_):
    #將最近一次 GPS 定位到的 300m 內門市設為預設監控
    latest_stores = latest_nearby_stores_map.get(user_id, [])
    if latest_stores:
        target_stores = list(latest_stores)
        update_user_data(user_id, target_stores=target_stores, last_signature="")
        reply_msg = f"✅ 已成功將剛才定位 300 公尺內的門市設為您的預設監控！\n目前預設門市：{format_store_names(target_stores)}"
    else:
        reply_msg = "⚠️ 找不到您的最近定位紀錄，請先傳送一則 LINE 定位再執行此指令喔！"
    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_show_status(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng):
    #查看個人目前設定狀態
    status_text = "💤 【休息中】" if is_paused else "⚡ 【監控中】"
    loc_status = "已定位" if (user_lat is not None and user_lng is not None) else "尚未傳送定位"
    store_list_display = format_store_names(target_stores) if target_stores else f"尚未綁定（{loc_status}）"
    store_status = f"📍 您的鎖定門市：\n{store_list_display}"
    reply_msg = f"📋 個人狀態：{status_text}\n\n🍽️ 您的願望清單：\n{wishlist}\n\n{store_status}"
    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_instant_query(event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng):
    #立即掃描所有預設門市庫存
    if needs_location_setup(target_stores, user_lat, user_lng):
        reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
        return

    update_user_data(user_id, is_paused=False)
    matches = get_and_filter_data(wishlist, target_stores, lat=user_lat, lng=user_lng)
    intro = f"🔍 查詢完畢（預設門市）：在 {len(set(i['store'] for i in matches))} 間店中找到 {len(matches)} 項商品。"
    reply_with_store_carousel(event.reply_token, intro, matches, wishlist)


def cmd_add_store(event, user_id, store_keyword, wishlist, target_stores, user_lat, user_lng):
    #手動新增預設門市（支援跨縣市多店同時監控）
    if not store_keyword:
        reply_msg = "⚠️ 請輸入想要新增的門市名稱喔！ (例: 新增門市 台中汝川店)"
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
        return

    #若使用者尚未有個人定位座標，先暫設台灣中心點作為地理編碼失敗時的保底值
    search_lat = user_lat if user_lat is not None else 23.9738
    search_lng = user_lng if user_lng is not None else 120.9820
    clean_keyword = store_keyword.replace("全家", "").strip()

    #先透過 OpenStreetMap Nominatim 地理編碼取得該店名的精準座標
    try:
        geo_url = "https://nominatim.openstreetmap.org/search"
        geo_headers = {"User-Agent": "FamilyFriendlyBot/1.0"}
        for query_str in [f"全家 {clean_keyword}", clean_keyword.replace("店", "")]:
            geo_res = requests.get(
                geo_url,
                params={"q": query_str, "format": "json", "countrycodes": "tw", "limit": 1},
                headers=geo_headers,
                timeout=10
            )
            if geo_res.status_code == 200 and geo_res.json():
                search_lat = float(geo_res.json()[0]["lat"])
                search_lng = float(geo_res.json()[0]["lon"])
                break
    except Exception as e:
        print(f"地理編碼查詢失敗，改用保底座標: {e}")

    match_keyword = clean_keyword[:-1] if (clean_keyword.endswith("店") and len(clean_keyword) > 2) else clean_keyword
    found_store_name, found_lat, found_lng = None, None, None

    #向全家官方 API 驗證該座標周邊是否有相符的官方店名
    for store in fetch_family_stores(search_lat, search_lng):
        s_name = store.get('name', '')
        if match_keyword in s_name or clean_keyword in s_name:
            found_store_name = s_name
            found_lat = float(store.get('latitude'))
            found_lng = float(store.get('longitude'))
            break

    if found_store_name:
        existing_names = format_store_names(target_stores)
        if found_store_name not in existing_names:
            store_entry = f"{found_store_name}|{found_lat}|{found_lng}"
            target_stores.append(store_entry)
            update_user_data(user_id, target_stores=target_stores, last_signature="")
            reply_msg = f"📍 成功加入門市（支援跨區同時監控）！\n官方名稱：【{found_store_name}】\n目前預設門市：{format_store_names(target_stores)}"
        else:
            reply_msg = f"⚠️ 門市「{found_store_name}」已經在您的預設清單裡面囉！"
    else:
        reply_msg = (
            f"❌ 找不到包含「{clean_keyword}」的全家門市（或該店目前非打折時段無庫存）。\n"
            f"💡 建議可直接點左下角「＋」傳送該分店附近的 LINE 定位，再輸入【設為預設】最準確喔！"
        )

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_remove_store(event, user_id, store_keyword, wishlist, target_stores, *_):
    #移除指定的預設門市
    matched_entry = None
    matched_name = None
    for saved_entry in target_stores:
        s_name = parse_store_entry(saved_entry)[0]
        if store_keyword in s_name:
            matched_entry = saved_entry
            matched_name = s_name
            break

    if matched_entry:
        target_stores.remove(matched_entry)
        update_user_data(user_id, target_stores=target_stores, last_signature="")
        reply_msg = f"🗑️ 已將門市「{matched_name}」移出您的預設監控！\n目前預設門市：{format_store_names(target_stores)}"
    else:
        reply_msg = f"⚠️ 您的預設門市清單裡找不到包含「{store_keyword}」的門市喔！"

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_add_item(event, user_id, item, wishlist, target_stores, user_lat, user_lng):
    #新增願望清單關鍵字
    if item and item not in wishlist:
        wishlist.append(item)
        update_user_data(user_id, wishlist=wishlist, is_paused=False, last_signature="")

        #若尚未設定位置或門市，先存好關鍵字並引導補設地點
        if needs_location_setup(target_stores, user_lat, user_lng):
            reply_msg = get_location_guide_text(f"✅ 已將「{item}」加入願望清單！")
            reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
            return

        matches = get_and_filter_data(wishlist, target_stores, lat=user_lat, lng=user_lng)
        intro_text = f"✅ 已將「{item}」加入清單！\n🔍 即時查詢結果：找到 {len(matches)} 項商品。"
        reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)
    else:
        reply_msg = f"⚠️ 「{item}」已經在清單裡面囉！"
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_remove_item(event, user_id, item, wishlist, target_stores, user_lat, user_lng):
    #移除願望清單關鍵字
    if item in wishlist:
        wishlist.remove(item)
        update_user_data(user_id, wishlist=wishlist, last_signature="")

        if needs_location_setup(target_stores, user_lat, user_lng):
            reply_msg = get_location_guide_text(f"🗑️ 已將「{item}」移出清單！")
            reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
            return

        matches = get_and_filter_data(wishlist, target_stores, lat=user_lat, lng=user_lng)
        intro_text = f"🗑️ 已將「{item}」移出清單！\n🔍 即時查詢結果：找到 {len(matches)} 項商品。"
        reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)
    else:
        reply_msg = f"⚠️ 清單裡找不到「{item}」喔！"
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


def cmd_query_single_store(event, user_id, target_store_name, wishlist, target_stores, user_lat, user_lng):
    #展開單一門市的所有符合商品（由輪播卡片下方「📋 查看本店全部」按鈕觸發）
    if not target_store_name:
        reply_msg = "⚠️ 請指定要查詢的門市名稱喔！"
        reply_with_menu_simple(event.reply_token, reply_msg, wishlist)
        return

    #優先匹配預設門市中的對應座標，若非預設門市（例如定位臨時查到的店）則使用當前定位座標
    query_stores = [s for s in target_stores if target_store_name in parse_store_entry(s)[0]]
    if not query_stores:
        if user_lat is not None and user_lng is not None:
            query_stores = [f"{target_store_name}|{user_lat}|{user_lng}"]
        else:
            reply_with_menu_simple(event.reply_token, get_location_guide_text(), wishlist)
            return

    store_matches = get_and_filter_data(wishlist, query_stores, lat=user_lat, lng=user_lng)
    exact_matches = [m for m in store_matches if target_store_name in m['store']]

    if exact_matches:
        actual_name = exact_matches[0]['store']
        lines = [f"🏪 【{actual_name}】", f"符合願望清單共 {len(exact_matches)} 項商品：\n"]
        for idx, it in enumerate(exact_matches, 1):
            qty_badge = f"🔥剩{it['qty']}個" if it['qty'] == 1 else f"剩{it['qty']}個"
            lines.append(f"{idx}. {it['name']}（{qty_badge}）")
        reply_msg = "\n".join(lines)
    else:
        reply_msg = f"😢 【{target_store_name}】目前沒有符合願望清單的友善食光商品（可能剛被搶光囉）。"

    reply_with_menu_simple(event.reply_token, reply_msg, wishlist)


#固定關鍵字指令對照表（取代超長 if/elif 判斷）
EXACT_COMMANDS = {
    "吃飽了": cmd_pause,
    "我吃飽了": cmd_pause,
    "清空清單": cmd_clear_wishlist,
    "我不挑食": cmd_random_pick,
    "我不知道要吃甚麼": cmd_random_pick,
    "什麼都吃": cmd_random_pick,
    "隨便": cmd_random_pick,
    "設為預設": cmd_set_default_stores,
    "清單": cmd_show_status,
    "目前清單": cmd_show_status,
    "立即查詢": cmd_instant_query,
}

#前綴參數指令對照表（較長前綴排在前面，避免「新增門市」被「新增」攔截）
PREFIX_COMMANDS = [
    ("新增門市", cmd_add_store),
    ("移除門市", cmd_remove_store),
    ("查詢門市", cmd_query_single_store),
    ("新增", cmd_add_item),
    ("移除", cmd_remove_item),
]


# ================= 9. LINE Webhook 路由與加密管理後台 =================
@app.route("/callback", methods=['POST'])
def callback():
    #接收 LINE 平台傳送過來的 Webhook 事件並驗證簽章
    signature = request.headers['X-Line-Signature']
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return 'OK'


def check_auth(username, password):
    #驗證管理員帳號與密碼
    return username == ADMIN_USER and password == ADMIN_PASS


def authenticate():
    #回傳 HTTP 401 觸發瀏覽器內建的 Basic Auth 登入視窗
    return Response(
        '請輸入管理員帳號密碼以存取後台。\n', 401,
        {'WWW-Authenticate': 'Basic realm="Login Required"'}
    )


def requires_auth(f):
    #路由裝飾器：保護 /admin 後台必須登入才能存取
    @wraps(f)
    def decorated(*args, **kwargs):
        auth = request.authorization
        if not auth or not check_auth(auth.username, auth.password):
            return authenticate()
        return f(*args, **kwargs)
    return decorated


@app.route("/admin", methods=['GET'])
@requires_auth
def admin_dashboard():
    #加密網頁管理後台：顯示總人數、所有使用者願望清單、預設門市與監控狀態
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT user_id, wishlist, target_stores, is_paused FROM users')
        users = cursor.fetchall()

    html = "<h2>🤖 全家友善食光機器人 - 加密管理後台</h2>"
    html += f"<p>目前總使用者人數：{len(users)} 人</p>"
    html += "<table border='1' cellpadding='8' cellspacing='0'>"
    html += "<tr><th>User ID (使用者代號)</th><th>願望清單</th><th>預設門市</th><th>狀態</th></tr>"

    for u in users:
        status = "💤 休息中" if u[3] == 1 else "⚡ 監控中"
        raw_stores = [s.strip() for s in u[2].split(',')] if u[2] else []
        clean_stores = ", ".join(format_store_names(raw_stores))
        html += f"<tr><td>{u[0]}</td><td>{u[1]}</td><td>{clean_stores}</td><td>{status}</td></tr>"

    html += "</table>"
    return html


# ================= 10. LINE 文字與定位事件總入口 =================
@handler.add(MessageEvent, message=TextMessage)
def handle_message(event):
    user_id = event.source.user_id

    #取得該使用者的最新資料庫狀態
    user_data = get_user_data(user_id)
    wishlist, target_stores, is_paused = user_data[:3]
    user_lat, user_lng = user_data[4], user_data[5]

    user_text = event.message.text.strip()

    #1. 切換飲食主題
    if user_text in THEMES:
        cmd_switch_theme(event, user_id, user_text, target_stores, user_lat, user_lng)
        return

    #2. 執行固定文字指令
    if user_text in EXACT_COMMANDS:
        EXACT_COMMANDS[user_text](event, user_id, wishlist, target_stores, is_paused, user_lat, user_lng)
        return

    #3. 執行帶參數的前綴指令
    for prefix, handler_func in PREFIX_COMMANDS:
        if user_text.startswith(prefix):
            arg = user_text.replace(prefix, "", 1).strip()
            handler_func(event, user_id, arg, wishlist, target_stores, user_lat, user_lng)
            return

    #4. 預設指令說明書（輸入任何未定義關鍵字時顯示）
    reply_with_menu_simple(event.reply_token, HELP_MESSAGE, wishlist)


@handler.add(MessageEvent, message=LocationMessage)
def handle_location(event):
    #接收使用者傳送的 GPS 定位，採「全家庫存 API ＋ OpenStreetMap」雙軌找出 300m 內門市
    user_id = event.source.user_id
    lat = event.message.latitude
    lng = event.message.longitude

    update_user_data(user_id, lat=lat, lng=lng)
    wishlist, target_stores, is_paused = get_user_data(user_id)[:3]

    nearby_stores_with_coords = []  #儲存 "店名|lat|lng"
    nearby_names_only = []          #儲存給使用者看的店名與狀態說明
    found_coords = []               #記錄已抓到的座標，供第二軌去重比對

    #第一軌：從全家友善食光 API 抓取「當下有庫存」的門市
    for s in fetch_family_stores(lat, lng, timeout=15):
        s_lat = s.get('latitude')
        s_lng = s.get('longitude')
        if s_lat and s_lng:
            s_lat_f, s_lng_f = float(s_lat), float(s_lng)
            dist = calculate_distance(lat, lng, s_lat_f, s_lng_f)
            if dist <= 300:
                s_name = s.get('name', '未知店名')
                nearby_names_only.append(f"{s_name} (有折扣品項)")
                nearby_stores_with_coords.append(f"{s_name}|{s_lat_f}|{s_lng_f}")
                found_coords.append((s_lat_f, s_lng_f))

    #第二軌：透過 OpenStreetMap Overpass API 補齊 300m 內「目前 0 庫存 / 非打折時段」的全家門市
    try:
        overpass_url = "https://overpass-api.de/api/interpreter"
        overpass_query = f"""
        [out:json][timeout:10];
        (
          node["name"~"全家|FamilyMart",i](around:300,{lat},{lng});
          way["name"~"全家|FamilyMart",i](around:300,{lat},{lng});
        );
        out center;
        """
        osm_res = requests.post(overpass_url, data={"data": overpass_query}, timeout=10)
        if osm_res.status_code == 200:
            for el in osm_res.json().get("elements", []):
                tags = el.get("tags", {})
                o_lat = el.get("lat") or el.get("center", {}).get("lat")
                o_lng = el.get("lon") or el.get("center", {}).get("lon")
                if not o_lat or not o_lng:
                    continue
                o_lat_f, o_lng_f = float(o_lat), float(o_lng)

                #若距離第一軌已抓到的門市小於 35 公尺，視為同一間店並跳過，避免重複列出
                if any(calculate_distance(o_lat_f, o_lng_f, fc_lat, fc_lng) < 35 for fc_lat, fc_lng in found_coords):
                    continue

                #優先萃取 branch 分店名作為未來 API 比對關鍵字
                branch = tags.get("branch", "").strip()
                raw_name = tags.get("name", "全家便利商店").strip()
                if branch:
                    clean_branch = branch if branch.endswith("店") else f"{branch}店"
                    store_key = clean_branch
                    display_name = f"全家 {clean_branch}"
                else:
                    store_key = raw_name.replace("全家便利商店", "").replace("FamilyMart", "").strip()
                    if not store_key:
                        store_key = "全家"
                    display_name = raw_name

                nearby_names_only.append(f"{display_name} (目前無折扣品項)")
                nearby_stores_with_coords.append(f"{store_key}|{o_lat_f}|{o_lng_f}")
                found_coords.append((o_lat_f, o_lng_f))
    except Exception as e:
        print(f"Overpass 補齊周邊門市發生錯誤: {e}")

    #寫入記憶體暫存，讓使用者接著輸入「設為預設」時可一鍵綁定所有偵測到的門市
    latest_nearby_stores_map[user_id] = nearby_stores_with_coords
    matches = get_and_filter_data(wishlist, target_stores, lat=lat, lng=lng, radius_meters=300)

    if nearby_names_only:
        stores_str = "\n".join([f"• {store}" for store in nearby_names_only])
        intro_text = (
            f"📍 定位成功！300公尺內共偵測到 {len(nearby_names_only)} 間全家：\n"
            f"{stores_str}\n\n"
            f"🔍 符合願望清單的折扣商品共 {len(matches)} 項。\n"
            f"💡 喜歡此區域可直接回傳【設為預設】（無庫存門市也會一併加入監控）！"
        )
    else:
        intro_text = "📍 定位成功！但周圍 300 公尺內沒有偵測到全家便利商店喔。"

    reply_with_store_carousel(event.reply_token, intro_text, matches, wishlist)


# ================= 11. 程式進入點 =================
if __name__ == "__main__":
    #1. 確保 SQLite 資料表已建立
    init_db()

    #2. 啟動背景定時排程執行緒（設為 daemon=True 確保主程式結束時自動回收）
    scheduler_thread = threading.Thread(target=run_scheduler)
    scheduler_thread.daemon = True
    scheduler_thread.start()

    #3. 啟動 Flask Webhook 伺服器（3000 埠口）
    print("🚀 啟動【伺服器...")
    app.run(host='0.0.0.0', port=3000)
