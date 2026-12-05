開始專案工作前，先讀 [MRT 開發入口](.agents/skills/mrt-development/SKILL.md)，再選本次任務的領域指引。

[完整手冊](docs/skills/mrt-development/README.md) 供人類閱讀，與 Codex 精簡版獨立維護。專案用途、架構、契約或操作變更時，同步更新兩份對應內容。Codex 精簡版保留關鍵限制與驗證入口，平常不預讀整份手冊。

## YOLO 文件

- 查 Ultralytics YOLO 的追蹤器、API 或參數時，優先用 `yolo_docs` 查公開的 `ultralytics/ultralytics` 儲存庫。涉及最新功能、預設值或版本差異時，對照 [Ultralytics 官網即時文件索引](https://docs.ultralytics.com/llms.txt) 與專案已安裝版本。
- 若當前工作階段尚未載入 `yolo_docs`，可用 `gitmcp` 查同一公開儲存庫，並直接核對原廠文件。

## 私人通用 skills

- 固定帳戶 `s711482308-crypto`、私人儲存庫 `s711482308-crypto/project-skills`；設定在 [.codex/remote-skills.json](.codex/remote-skills.json)。
- 讀取一律使用 `python .codex/scripts/read-remote-skills.py`。以 `--list` 列出已核對版本的檔案路徑及 blob ID，以 `--path <路徑>` 讀單檔。帳戶、儲存庫或 `private=true` 核對失敗即停。
- 直接使用既有 GitHub 憑證；不輸出憑證、不交給 GitMCP、不改權限。一般讀取只留記憶體，不 clone 或使用舊副本。
- 預設唯讀；僅使用者明確指定同步此私人儲存庫時才更新，必要驗證暫存限本專案內並於完成後清除。MRT 專案不推送。
