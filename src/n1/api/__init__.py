"""HTTP 層（標準ライブラリの WSGI）。最上位の層で、ほかの部品を組み立てて HTTP に出す。

入口：`n1.api.serve`（起動）、`n1.api.app`（アプリの組み立て）、`n1.api.router`（Request・Response）、
`n1.api.routes_*`（API）、`n1.api.ui.*`（画面の URL）。HTML の部品は n1.web にあり、n1.web から n1.api は見えない。
"""
