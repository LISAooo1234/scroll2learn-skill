# HTML 学习页输入

用 scripts/render_learning_page.py 复用阅读布局，把时间花在图解与讲解上。渲染器只排版已经写好的内容，不会从分享链接生成知识，也不判断作者是否真的讲过这些结论。

    python3 <skill-dir>/scripts/render_learning_page.py \
      --input <cache-dir>/learning-page.json \
      --output <cache-dir>/learning-page.html

输入为 UTF-8 JSON；图片路径相对 JSON 所在目录。输出只需一个 HTML 文件，CSS、原生 SVG、PNG/JPEG/GIF/WebP 均内嵌，可离线打开或复制到另一台电脑。来源链接点击时才访问网络。无需前端依赖、浏览器插件或 Web 服务。

## 页面字段

| 字段 | 内容 |
| --- | --- |
| title | 本次学习的问题，而不是“知识总结” |
| summary | 开头直接回答问题的一小段话，随后进入讲解 |
| coverage | 实际读到的正文、图片、口播时间段及未读取部分；页面默认收起 |
| sources | 实际依据的材料列表：每项有唯一 id、title，可加 url 和 note |
| sections | 按推理顺序组织的章节，每项有 title、blocks，可加 id、intro |

sources 的 url 只接受 HTTP(S)。本地资料可以省略 URL，在 note 说明材料与实际覆盖。不要放登录凭证或缓存的签名媒体下载地址。id 以字母开头，后面可用字母、数字、下划线、连字符、点、冒号。章节 ID 不使用 sources、source-、figure- 前缀。

## 内容块

每个 block 用 type 指定形式；可加 source_ids 数组，将来源放在该解释或图下方，点击可到页尾材料详情。普通文本会转义成正文，不能写 HTML/Markdown 标签来排版。

| type | 字段 |
| --- | --- |
| text | text：一段完整解释；换行保留 |
| list | items：字符串数组，适合条件或并列要点 |
| steps | items：每项为 title、text，解释为什么这一步必要、改变了什么 |
| compare | headers：至少两列表头；rows：二维字符串数组，列数一致 |
| callout | title、text；可选 tone 为 note / neutral / warning |
| code | text；可选 language，仅展示，不执行 |
| figure | file、alt、caption、credit |
| quiz | question、answer；可选 hint。答案默认折叠，原生点击展开 |

figure 的 credit 明确写“作者原图 · 第 2 页”“视频画面 · 03:20”或“原创机制图解”等，区分真实材料与补充图。alt 描述图表达的关系，caption 告诉读者应该观察哪里、它怎样支持正文。装饰封面和仅写标题的卡片不算学习图解。

原生 SVG 用矩形、连线、路径、文字、defs、marker、局部 url(#id) 等画结构、过程或对照。用 font-family、fill、stroke 等 presentation attributes 设置字体和颜色；SVG 的 style 标签与 style 属性均不接受，即使它们只用于字体。不要用脚本、事件、foreignObject、动画或外部资源。每幅图的内部 ID 会加前缀，避免多图引用冲突。复杂横图在窄屏可横向查看，文字仍应够大，优先减少节点和无关细节。作者截图用 PNG/JPEG，避免无意义地整图重画。

## 最小可运行例子

假设同目录有一幅已经画好的 mechanism.svg：

    {
      "title": "为什么记下结果，还需要记下它发生的条件？",
      "summary": "结果适合快速回忆；条件帮助判断这次能否复用，避免把一次成功当成通用规则。",
      "coverage": "依据用户提供的第 1 页笔记；原图只提出问题，机制和例子是本次补充。",
      "sources": [
        {
          "id": "note",
          "title": "用户提供的知识笔记",
          "note": "已读取第 1 页正文与配图；未读取评论。"
        }
      ],
      "sections": [
        {
          "title": "从一次结果到可复用的经验",
          "blocks": [
            {
              "type": "text",
              "text": "同一办法可能在不同条件下产生相反结果。保存条件、行动与观察结果，才能在下一次先对照条件，而不是机械重复动作。这是本次补充，不是作者的原话。",
              "source_ids": ["note"]
            },
            {
              "type": "figure",
              "file": "mechanism.svg",
              "alt": "条件、行动与结果被一起记录，下一次先对照条件，再决定是否复用。",
              "caption": "沿箭头看：记录的是因果过程，复用前还有一次条件检查。",
              "credit": "原创机制图解"
            },
            {
              "type": "quiz",
              "question": "一次成功之后，最值得补记哪一项？",
              "answer": "补记当时的条件与失败边界。下次条件变化时，它们帮助判断原办法是否仍适用。"
            }
          ]
        }
      ]
    }

渲染前会检查来源、解释正文、至少一幅图、图片存在和基本格式、来源 ID 与表格结构。失败不会覆盖已有 HTML。输出没有生成成功时，不能把收件箱条目标成 done。

这些检查只挡住空页、目录页和损坏素材；最后仍要看实际页面。核对图的标签、箭头与正文一致，截图范围与 credit 真实，步骤讲了“为什么”，参考答案能检验理解。无需为了凑字段把短问题写成整门课程。
