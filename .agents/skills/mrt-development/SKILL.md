---
name: mrt-development
description: 開發、操作或檢查 MRT 本機影片與攝影機分析工作台時使用，依任務選擇服務、節點、推論與播放指引。
---

# MRT 開發

`backend/server.py` 啟動 FastAPI，`frontend/src/main.ts` 載入工作台。節點套件在 `nodes/`，目前接線與預設值見 [pipeline.json](../../../assets/backend/pipeline.json)。分析結果只留在記憶體，未用完的鏡頭原始片段須保留。

需要通用開發與驗證方法時，依任務讀取[本地共用 skills](../) 中對應的 `SKILL.md`。

| 任務 | 指引 |
| --- | --- |
| 啟停、環境與測試命令 | [操作](references/operations.md) |
| 模組依賴、設定保存或圖編譯 | [架構與交易](references/architecture.md) |
| 來源接入、鏡頭探測與服務回歸 | [後端](references/backend.md) |
| 工作擁有權、批次停止、狀態同步與資料釋放 | [生命週期](references/runtime-lifecycle.md) |
| 畫布、表單、草稿或前端狀態 | [前端](references/frontend.md) |
| 修改 CLI、HTTP 或設定格式 | [公開介面](references/interfaces.md) |
| 宣告節點、模型接點、資源或文案 | [節點 SDK](references/node-sdk.md)、[資源與語言表](references/node-assets.md) |
| 偵測、追蹤、動作時序或 Re-ID | [推論](references/inference.md) |
| 播放、緩衝與逐幀對齊 | [播放](references/playback.md) |

驗收自訂套件、多來源整合或變更 RTC 依賴時，分別讀[節點擴充驗證](references/node-extension-validation.md)、[批次驗證](references/batch-validation.md)或[RTC 相容](references/rtc-compatibility.md)。
