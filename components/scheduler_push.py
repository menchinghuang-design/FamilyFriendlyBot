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


