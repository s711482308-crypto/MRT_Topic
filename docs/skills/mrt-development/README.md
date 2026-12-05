# MRT 開發手冊

MRT 在本機分析影片與鏡頭輸入。後端依節點圖執行模型，工作台用來管理來源、編輯流程及監看結果。

## 按工作情境閱讀

| 工作 | 指引 |
| --- | --- |
| 安裝環境、啟停服務、操作工作台、執行測試 | [操作與驗證](references/operations.md) |
| 找出模組責任、依賴方向或設定保存位置 | [架構與設定交易](references/architecture.md) |
| 修改後端、排查鏡頭無法加入或圖執行失敗 | [後端與來源探測](references/backend.md) |
| 修改草稿、表單、快捷鍵或介面狀態 | [前端工作台](references/frontend.md) |
| 修改 CLI、HTTP、WebSocket 或設定格式 | [腳本與公開介面](references/interfaces.md) |
| 新增節點、宣告接點、上傳模型或翻譯欄位 | [節點 SDK](references/node-sdk.md)、[資源與語言表](references/node-assets.md) |
| 替換模型或調整偵測、追蹤、動作辨識與跨來源關聯 | [模型與推論](references/inference.md) |
| 排查批次啟停、狀態同步、記憶體或原始片段釋放 | [工作與資料生命週期](references/runtime-lifecycle.md) |
| 排查播放緩衝、FPS、疊框錯位或尾幀 | [播放與逐幀對齊](references/playback.md) |
| 升級 RTC 依賴或排查 STUN 關閉競態 | [RTC 相容與交易回歸](references/rtc-compatibility.md) |
| 驗收自訂節點或多來源批次 | [節點擴充驗證](references/node-extension-validation.md)、[多來源與混合批次驗證](references/batch-validation.md) |

## 私人共用技能

在專案根目錄執行下列命令。第一行核對帳戶、私人儲存庫與讀取權限，列出該版本的檔案路徑與 blob ID。第二行讀取單一檔案，可將 `README.md` 換成清單中的技能路徑。

```powershell
python .codex/scripts/read-remote-skills.py --list
python .codex/scripts/read-remote-skills.py --path README.md
```

[來源設定](../../../.codex/remote-skills.json) 指定私人儲存庫。[讀取程式](../../../.codex/scripts/read-remote-skills.py) 使用既有 GitHub 憑證，在記憶體內讀取通過核對的版本。私人來源同步與兩份 MRT 文件的維護規則見 [專案指引](../../../AGENTS.md)。
