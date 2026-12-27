"""L6 最小 UI の部品（テンプレート・静的ファイル・他層の service への差し込み口・HTML の組み立て）。

n1.api より下の層で、n1.api を import しない（逆向きは tests/l1/test_layers.py が確かめる）。入口：
`n1.web.render`（Raw・escape・render_file。元は n1.api.render）、`n1.web.services`（他部品への差し込み口）、
`n1.web.views`・`n1.web.components`・`n1.web.pages.*`（HTML の組み立て）、`n1.web.strings`・`n1.web.format`。
"""
