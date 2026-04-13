# Renaiss Card Tool 🃏

卡片查價工具 — Renaiss marketplace 查詢 + Web2 多站比價

## 功能

### 🃏 Renaiss 搜尋
- 查詢 [Renaiss.xyz](https://www.renaiss.xyz) 上架的 PSA 鑑定卡片
- 篩選：上架狀態、PSA 等級、價格區間、利潤計算
- **嚴格連號查詢**：找出 PSA 序號連續的卡片組合（2連/3連）
- **PSA 快速查連號**：輸入目標序號，自動查找相鄰連號

### 💰 Web2 比價
- **後端爬蟲**（直接顯示結果）：PriceCharting、Yahoo JP 拍賣
- **一鍵直達連結**（擋爬蟲的站）：eBay、TCGPlayer、Cardmarket、130point、Mercari、蝦皮、露天、駿河屋 等

## 安裝

```bash
pip install flask requests beautifulsoup4
```

## 使用

```bash
# Windows
run_renaiss_webui.bat

# 或直接
python renaiss_webui.py
```

瀏覽器自動開啟 `http://127.0.0.1:7860`

## CLI 模式

`renaiss_offline.py` 也可以獨立使用：

```bash
# 列出所有上架卡片（掛單價 ≤ $100）
python renaiss_offline.py --max-ask 100

# 找 PSA 10 的 3 連號組
python renaiss_offline.py --grade 10 --strict --group-size 3

# 找利潤 > 20% 的卡片
python renaiss_offline.py --min-profit-pct 20
```

## 技術

- **後端**：Flask + requests + BeautifulSoup
- **前端**：純 HTML/CSS/JS（暗色主題）
- **資料源**：Renaiss tRPC API (`collectible.list`)
- **爬蟲**：並行抓取，失敗自動降級為直達連結

## 截圖

暗色主題，兩個 Tab 切換：Renaiss 搜尋 / Web2 比價

## License

MIT
