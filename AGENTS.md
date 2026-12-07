開始專案工作前，先讀 [MRT 開發入口](.agents/skills/mrt-development/SKILL.md)，再選本次任務的領域指引。

[完整手冊](docs/skills/mrt-development/README.md) 供人類閱讀，與 Codex 精簡版獨立維護。專案用途、架構、契約或操作變更時，同步更新兩份對應內容。Codex 精簡版保留關鍵限制與驗證入口，平常不預讀整份手冊。

## YOLO 文件

- 查 Ultralytics YOLO 的追蹤器、API 或參數時，優先用 `yolo_docs` 查公開的 `ultralytics/ultralytics` 儲存庫。涉及最新功能、預設值或版本差異時，對照 [Ultralytics 官網即時文件索引](https://docs.ultralytics.com/llms.txt) 與專案已安裝版本。
- 若當前工作階段尚未載入 `yolo_docs`，可用 `gitmcp` 查同一公開儲存庫，並直接核對原廠文件。

## 本地共用 skills

- 依任務從 [本地共用 skills](.agents/skills/) 選擇並讀取對應的 `SKILL.md`。技能入口與支援檔都在專案內，可離線讀取。
- 完整說明見 [共用技能手冊](docs/skills/README.md)。
- 共用 skills 來自私人儲存庫。MRT 專案不推送。
