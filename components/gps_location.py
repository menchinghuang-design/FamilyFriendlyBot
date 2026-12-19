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


