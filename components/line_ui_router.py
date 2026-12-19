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



