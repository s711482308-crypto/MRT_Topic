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

## 本地共用技能

依工作情境查閱[共用技能手冊](../README.md)。Codex 使用[專案內的技能目錄](../../../.agents/skills/)，可離線讀取技能入口和附檔。

本地副本取自私人共用技能來源的提交 `e8e28f34faf5f971bbb5c83ed7cbc612b0ad2c1a`。
