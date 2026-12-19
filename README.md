全家友善食光機器人 - 這是一個LINE 機器人，可用來查詢附近全家便利商店的友善食光折扣商品，也有定時推播功能。

檔案說明：

family_friendly_robot.py：整合後的主程式，直接跑這支就可以。
components_raw/：之前開發時拆開寫的各個模組原始檔，純粹留作紀錄，。

申請 LINE Bot 步驟：

1. 到 LINE Developers 網站登入，建立一個 Provider。
2. 在裡面建立一個 Messaging API 的 Channel。
3. 到 Basic settings 複製 Channel secret。
4. 到 Messaging API 最下面按 Issue，複製 Channel access token。
5. 把 Webhook URL 設成 https://你的網址/callback，然後打開 Use webhook。

執行方式：

先安裝需要的套件：
pip install flask line-bot-sdk requests schedule

接著設定環境變數：
export LINE_CHANNEL_SECRET="你的 Channel secret"
export LINE_CHANNEL_ACCESS_TOKEN="你的 Channel access token"
export ADMIN_USER="admin"
export ADMIN_PASS="你想設的後台密碼"

然後執行主程式：
python family_friendly_robot.py

資料輸入跟指令：

定位與門市：
直接用 LINE 的「＋」傳送位置資訊，會找周圍 300 公尺內的全家。
設為預設：把剛剛定位到的門市加進預設監控。
新增門市 店名 / 移除門市 店名：手動新增或刪掉鎖定的門市（例如：新增門市 台一宿舍店）。
查詢門市 店名：只看某一家店的全部符合商品。

願望清單：
點卡片上的六個主題按鈕可以直接切換分類。
新增 品項 / 刪除 品項：自己加想吃的關鍵字（例如：新增 泡芙）。
清空清單：把願望清單清掉。

其他指令：
立即查詢：馬上查一次庫存，如果原本在休息狀態也會順便恢復。
隨機推薦：不知道吃什麼的時候隨機抽一樣。
目前清單：看現在的願望清單跟鎖定門市。
吃飽了：暫停推播，等到下個用餐時段會自動打開。
使用說明：忘記指令可以輸入這個看提示。

管理後台：

程式啟動後，打開瀏覽器連到 http://你的網址:3000/admin（或本機 http://localhost:3000/admin）。
登入帳號密碼就是環境變數設定的 ADMIN_USER 和 ADMIN_PASS，沒有設定密碼的話會進不去。
登入後可以看到目前總共有多少使用者，以及每個人的 User ID、願望清單、預設門市跟目前是在監控中還是休息中。
