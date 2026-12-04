# 技能設計與參考依據

核對日期：2026-11-25。本頁記錄技能組織與驗證方式的參考快照，方便後續比較；日常開發仍依本專案的實作與對應領域指引。

## 參考的大型專案

| 來源快照 | 觀察與採用範圍 |
| --- | --- |
| [Next.js 開發指引](https://github.com/vercel/next.js/blob/bd02023153773d7595973ae9073d6b67f72ca2c2/AGENTS.md#L64-L94) | 依原始碼、測試、型別或原生層改動選不同檢查；本專案據此補上單檔測試入口，保留跨域回歸命令。 |
| [Next.js 測試技能](https://github.com/vercel/next.js/blob/bd02023153773d7595973ae9073d6b67f72ca2c2/.agents/skills/run-tests/SKILL.md#L80-L88) | 被忽略的檔案仍可能是必要 fixture。清理前應核對生成者、消費者與重建方式；MRT 的輸入與鏡頭片段依原有資料保留契約管理。 |
| [Next.js 旗標技能](https://github.com/vercel/next.js/blob/bd02023153773d7595973ae9073d6b67f72ca2c2/.agents/skills/flags/SKILL.md#L15-L32) | 依設定的實際消費位置決定接線範圍。契約修改沿宣告、產生、傳輸與消費端追查。 |
| [VS Code 啟動技能](https://github.com/microsoft/vscode/blob/d8b0b6fc93e3027e3dae61d348d73f8b3f33c59c/.agents/skills/launch/SKILL.md#L22-L24) | 產物存在與對應目前版本是不同條件。檢查實際環境、來源及產物是否更新，再判定驗證證據。自有程序或暫存用精確身分清理。 |
| [Vercel 技能索引](https://github.com/vercel-labs/agent-skills/blob/5a37a6329fbad3666c3207392a6a7c0110e92efb/skills/react-best-practices/SKILL.md)、[版本適用範圍](https://github.com/vercel-labs/agent-skills/blob/5a37a6329fbad3666c3207392a6a7c0110e92efb/skills/composition-patterns/SKILL.md) | 入口交代觸發情境、重要性與細節位置，版本相關規則按適用條件讀取。MRT 的摘要與路由沿用自身 Python／TypeScript 架構。 |

## MRT 的具體調整

- 精簡版先交代後端 factory、前端入口與流程設定，再依來源探測、服務交易、前端、介面、推論或播放選讀。
- 新增鏡頭的路徑是來源請求、探測與 catalog；播放排程與 metadata 對齊另由媒體指引處理。
- 操作指引先提供可選的單檔測試與改動檔檢查；需要跨域驗證時，再使用完整回歸入口。記錄實際執行的範圍、結果及尚未驗證的限制。
- 啟動服務時沿用專案環境及隔離要求；建立、發現或沿用產物後，仍核對它是否對應目前來源。
- `assets/frontend/dist` 是建置輸出；`assets/backend/sources` 是使用者輸入；`assets/backend/input-cache` 受消費進度與租用控制。三者有不同的所有權與清理條件。

## 兩份文件如何維護

Codex 精簡版保留會改變實作決策的事實與按需路由；本手冊保留完整背景、流程、例子與驗證說明。兩份各自在自己的資料夾維護，修改相同功能或契約時同步核對相關事實。

新知若只是修正現有規則，就更新對應頁面。只有可獨立重複使用的工作流程才另建技能；日常入口不預讀本頁、完整手冊或全部參考文件。
