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


