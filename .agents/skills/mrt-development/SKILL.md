---
name: mrt-development
description: MRT 專案的全域大方向與技能導航；開始開發、操作或檢查此儲存庫時使用。
---

# MRT 開發大方向

- Skills 只保留關鍵要求，介面與參數以目前程式和設定為準。
- 優先擴充既有功能並沿用技術與命名。
- 每個檔案維持清楚職責，不為縮短行數拆檔。
- 只有真實共用需求才抽出共用能力，不建立空層級。
- 資源集中於 assets。
- 重構後清除確認未使用的程式與包裝。
- 分析結果與 overlay metadata 僅留在記憶體，不保存或匯出。
- 驗證不另存 QA 結果。
- 來源影片、模型、設定與前端建置資產依原有用途保存。
- 已授權的鏡頭原始輸入可暫存於 assets/backend/input-cache，與分析結果分開管理。
- 使用根目錄 start.ps1 自動檢查環境、依賴與前端建置後啟動。
- 需要開發工具時使用 start.ps1 的 -Dev 選項。
- 專案 Python 安裝與啟動限定同一 backend/.venv 隔離環境。
- 前端依賴留在 frontend/node_modules。
- 不做全域安裝。
- 正常停止使用 Ctrl+C。
- 必要時由根 stop.ps1 核對程序後停止。
- 依變更範圍執行有意義的型別、lint、單元與流程檢查。

## 任務導航

- 後端結構或介面變更使用 [後端大方向](../mrt-backend/SKILL.md)。
- 前端結構或 UI 變更使用 [前端大方向](../mrt-frontend/SKILL.md)。
- 模型、非同步推論或追蹤補償變更，再讀 [推論專題](../mrt-inference/SKILL.md)。
- 視訊、逐幀對齊或播放效能變更，再讀 [播放專題](../mrt-playback/SKILL.md)。
