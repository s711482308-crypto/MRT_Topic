# 節點資源與語言表

改 Schema 資源欄位、上傳或節點文案時讀取。

## 資源邊界與上傳

- 路徑相對於定義節點的實體套件 resources，以 `self.context.asset_path` 解析，不以 kind 拼目錄；拒絕絕對路徑、.. 及 symlink／junction 越界。
- Schema 使用 widget=asset、asset_kind=model/config/labels 與 extensions；舊 widget=model 仍支援。副檔名符合不代表部署／模型相容。
- 套用前驗所有 Schema 資源邊界；提供者的 `resource_fields` 指定啟動必要檔案，邏輯不重複宣告借用模型資源。action_model 可未配置，handle 存在不代表有效模型／結果。
- 上傳到 resources/uploads 的唯一位置，不覆寫；成功且原節點仍有效才改草稿，另需套用。資源不進原始碼快照，新增權重不重載模組。
- `/api/node-assets?node_kind=<kind>&field=path`：GET 列檔，multipart POST 用 file。巢狀 field 逐層重複 query，不合成 dotted 值；resource_fields 用 Python 屬性 dotted 路徑，alias 分工依 [SDK](node-sdk.md#設定與表單)。

## 節點語言表

包內 locales.json 維護支援語言；名稱／分類／欄位用 title_key／category_key 等引用 `nodes.<package或kind>.` 鍵。共用 UI 文案留前端語言表，同包模型／邏輯可共用欄位翻譯。reload 更新語言快照，重複鍵、非字串或錯格式拒絕載入。

入口：[node_assets 服務](../../../../backend/src/server/services/node_assets.py)、[node-assets API](../../../../backend/src/server/api/node_assets.py)、[前端選擇器](../../../../frontend/src/features/workflow/presentation/asset-picker.ts)。回歸：[資源](../../../../backend/tests/test_node_assets.py)、[語言表](../../../../backend/tests/test_node_locales.py)。
