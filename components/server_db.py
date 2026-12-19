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


