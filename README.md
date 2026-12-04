# MRT Server

本機影片與攝影機分析服務，提供可擴充的資料流節點及 TypeScript 工作台。

## 啟停

需要 Python 3.10+、Node.js 22.12+。在專案根目錄執行：

```powershell
.\start.ps1
```

正常停止在服務終端按 Ctrl+C；需要從另一個終端停止時執行：

```powershell
.\stop.ps1
```

預設工作台位址為 [MRT 工作台](http://127.0.0.1:8765)。環境、啟停參數、工作台操作及驗證命令見 [操作指引](docs/skills/mrt-development/references/operations.md)。

## 文件入口

本專案維護兩份獨立版本：

- **人類閱讀**：[完整開發手冊](docs/skills/mrt-development/README.md)，含架構說明、操作流程、驗證步驟與領域細節。
- **Codex 使用**：[精簡開發入口](.agents/skills/mrt-development/SKILL.md)，先理解專案，再按任務讀取必要限制與程式入口。

兩份各自保有內容；修改功能、契約或操作時同步維護。Codex 平常只讀精簡版及所需領域，避免每次載入完整手冊。

實際設定見 [pipeline.json](assets/backend/pipeline.json)，套件及模型文件見 [節點目錄](nodes/README.md)。
