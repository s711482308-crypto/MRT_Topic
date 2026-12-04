---
name: mrt-development
description: MRT 專案的開發與操作入口；開始修改、操作或檢查此儲存庫時使用。
---

# MRT 開發

MRT 以 Python 節點圖分析影片／鏡頭，FastAPI 提供服務，原生 TypeScript／Vite 工作台控制與播放。`backend/server.py` 啟動 `app.application:build_app`；`frontend/src/main.ts` 進入工作台，演算法在 `nodes/`，流程設定在 `assets/backend/pipeline.json`。

核心不匯入具體節點，前端不重做辨識；shared 不反向依賴 feature。分析結果只留記憶體；未用完的鏡頭原始片段不得刪除。

僅讀本次相關指引：
- 環境／命令：[操作](references/operations.md)。
- 來源／鏡頭探測／服務交易：[後端](references/backend.md)。
- 互動／狀態：[前端](references/frontend.md)。
- API／CLI／節點：[介面](references/interfaces.md)。
- 模型／時序：[推論](references/inference.md)。
- 視訊／緩衝：[播放](references/playback.md)。

預設與型別以程式宣告為準。改功能或介面時，同步維護獨立人類版 `docs/skills/mrt-development/`。
