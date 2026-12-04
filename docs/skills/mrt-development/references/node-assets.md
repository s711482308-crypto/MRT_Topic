# 節點資源與語言表

本頁維護套件資源、上傳介面與文案。節點作者入口及設定別名規則見 [節點 SDK](node-sdk.md)，保存交易見 [架構邊界](architecture.md)，操作見 [操作指引](operations.md)。

## 資源邊界與上傳

資源一律相對於定義節點的實體套件 `resources/`，使用 `self.context.asset_path(value)` 解析。不可用 `kind` 拼接目錄；絕對路徑、`..` 與 symlink／junction 越界都會拒絕。套件改名時，資源相對設定仍可沿用。

欄位 metadata 使用 `widget: "asset"`，並指定 `asset_kind: "model" | "config" | "labels"` 及允許的 `extensions`。舊的字串 `widget: "model"` 仍支援。UI 列出對應套件內符合副檔名的檔案；格式篩選不代表模型與部署契約已相容。

所有 Schema 宣告的資源路徑在套用前驗證套件邊界。模型提供者的 `resource_fields = ("path",)` 等宣告另指定會阻擋工作啟動的必要檔案；詳細宣告以節點為準。邏輯節點不重複宣告借用模型的資源欄位。

`action_model` 保留可未配置的能力：資源未就緒時回報未配置／失敗狀態，不能將 typed handle 存在當成已有有效模型或分析結果。

```text
resources/
  model.onnx
  deployment.json
  labels.txt
  uploads/<唯一識別碼>/<檔名>
```

上傳新增唯一位置，不覆寫既有檔案。成功上傳且原節點仍有效時才修改草稿；上傳與套用分開進行。資源不進入原始碼快照，因此新增權重不會重載 Python 模組。

`GET /api/node-assets?node_kind=<kind>&field=path` 查詢該節點的 Schema 資源欄位；內建模型權重選對應提供者的 kind，自訂節點也可宣告其他自有資源。同 URL 的 multipart `POST` 使用欄位 `file`。巢狀欄位的 `field` 依路徑逐層重複，不合成 dotted query 值；`resource_fields` 的 Python 宣告則使用 dotted 路徑。

## 節點語言表

節點文案放在包內 `locales.json`，共用 UI 按鈕文案由前端共用語言表維護：

```json
{
  "zh-TW": {"nodes.my_node.title": "我的節點", "nodes.my_node.threshold": "門檻"},
  "en": {"nodes.my_node.title": "My node", "nodes.my_node.threshold": "Threshold"}
}
```

節點以 `title_key`／`category_key` 引用名稱與分類，欄位 metadata 用 `title_key` 引用文案。鍵值以 `nodes.<套件或 kind>.` 區隔；同套件的模型及邏輯可共用欄位翻譯，每種支援語言提供對應值。目錄重載更新語言快照，重複鍵、非字串或錯誤格式會拒絕載入。

