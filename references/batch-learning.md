# 批量收件与阶段性学习

## 输入场景

允许用户一次粘贴多条平台分享消息/Markdown链接/纯URL，也可分几天陆续添加后说“整理这批”“这周集中讲一下”。不要求用户先整理成固定表格，不要求每条都标注主题。用户写了明确关注点则保留；模糊备注不要猜着绑定。

先用 knowledge_inbox.py add 提取与去重，此步骤只处理文本，不访问抖音/小红书。识别出的同平台同内容 ID 合并；短链接未展开时只按精确 URL 去重，打开得到真实 ID 后再人工/工具合并，不承诺已完成语义去重。小红书必要分享参数保留，不能只保存删掉参数后的内容ID。

用户对整批说“关注Agent协作”“用20分钟讲解”时，Agent将明确全局要求传给 add --batch-note/--learning-minutes，不能只写在聊天中而在定时处理时丢失。脚本不猜模糊备注该属于哪条；整批要求与单条备注分别保存。重复添加相同内容/要求会复用批次，不重置done。

重复条目保留首次收集时间和处理状态，不把已经讲解的 done 条目重新变成 pending。用户只是收集就先入箱；用户要求总结/讲解时才处理这批。

可用命令（先看 --help，<skill-dir> 指本 Skill 实际目录）：

```text
python <skill-dir>/scripts/knowledge_inbox.py add --input <多条分享消息.txt> --batch-note <本批学习目标> --learning-minutes 20
python <skill-dir>/scripts/knowledge_inbox.py list --status pending --limit 20
python <skill-dir>/scripts/knowledge_inbox.py get --key <条目key>
python <skill-dir>/scripts/knowledge_inbox.py set-status --key <条目key> --status done --result <实际讲解文件>
```

默认是本机用户缓存中的 inbox.json，可 --queue 指定其他明确文件。它不是云端同步服务，不把各机器分别有队列说成已经跨设备同步。导出仅在确有需要时执行；当前机器登录态不随清单迁移。

按天/周取件时用 list 的 --since/--before（带时区的 ISO 时间）筛选，并用 --offset 分页；按客户端时区换算边界，不猜主机时区。list 只给小摘要，get 按 key 取单条实际分享链接/备注，不为了读取一条而导出整个队列。

**消费时不递增过滤集合的offset。** 每页改状态后pending集合会缩小，继续offset翻页会漏项。用 claim --limit N 原子领取一批并标processing，处理完后重新claim；或始终取pending的offset0。offset只用于不改变状态的查看。中断留下processing时明确恢复/标blocked，不把未产出讲解的任务当done。

浏览器已确认短链目的地后，可用 merge --from-key <短链key> --verified-url <实际完整URL> 合并。它保留done、备注、批次和首次时间，并记别名，后续再贴原短链也不新增重复。不能根据相似标题猜目的地。

## 处理批次

1. 先检查已讲解内容和当前待处理数，说明本批范围；不重复下载/转录。列表很大时先输出来源/标题短清单，避免全部正文同时进上下文。
2. 同一消费者串行claim取件；实际产出讲解后用 --result 文件登记done。网页风控/权限阻碍标 blocked 并写明原因，本轮不重试。用户要跳过才标 skipped。失败不会阻止其余可读条目，但最终列出未处理项。
3. 内容平台按已有单篇流程读取，尤其小红书串行、不并发抓取、不为了批量绕过访问限制。公开链接能收集成功不代表正文一定已读取。
4. 每条先形成短“知识卡”：来源、实际覆盖、主题、关键论点、作者例子/证据、值得追问之处。原文/口播留在文件，卡片进批次上下文。
5. 按知识主题合并，例如 Agent 协作、上下文与记忆、RAG、RL 奖励设计。标明各论点来源和作者间分歧，保留具体例子；不要把互相转述同一论文的多条视频当多份独立证据。

批次正式学习交付默认是一份可离线阅读的主题 HTML，小节分别给来源与实际覆盖，图解串联共同机制；不要把各条短知识卡直接拼成最终页面。生成与质量检查按 [图文学习页](learning-notes.md)。

用户只要“总结这批”时给主题地图和重点，再选最能串起主线的部分展开。用户要“固定时间讲解和学习”时按其可用时长安排小课：先补必要概念，再比较观点和实例，最后给少量自测/追问。学习时间和本次范围未知时可提出一份可调整的安排，不宣称每条已深读。深挖项留入下一批或用户指定后展开，不默默丢弃。

done 只表示本条已生成讲解，不表示用户已掌握知识。复习时根据用户反馈与实际答题调整，不自动写入“已学会”。

## 收件箱与定时是两层

成熟形态：手机分享链接 → 明确的个人收件箱 → 去重/新条目队列 → 定时处理已收集项 → 主题小课与复习。

输入方式可以换：

- **批量粘贴/本地清单**：当前就能用，不增加账号或服务；用户隔天/每周发一批即可。
- **稍后阅读/书签服务**：用用户选定服务的手机分享扩展保存链接，再通过授权API或导出读取新增。Readwise Reader/Raindrop等服务只是候选，不能假定用户已注册或承诺解析抖音口播/小红书正文。
- **飞书个人收件箱**：用户把链接发给明确的应用机器人，或提交到个人表单/表格；授权后按消息/记录ID增量入队。群自定义webhook机器人主要用于推送，不等同于能接收用户消息的应用机器人。只读取选定收件箱，不全局检索个人消息。

当前官方参考（2026-12-06）：[Raindrop手机分享](https://help.raindrop.io/mobile-app/)与[导出](https://help.raindrop.io/export/)可承接URL清单，[集合API](https://developer.raindrop.io/v1/raindrops/multiple)可供授权后定时读取；[Readwise Reader保存入口](https://docs.readwise.io/reader/docs/saving-content)与[API](https://readwise.io/reader_api)支持同样的收集/增量读取思路。它们保证的收集能力不等于已读到抖音口播或小红书正文。

飞书入口的官方依据：[接收消息事件](https://open.feishu.cn/document/server-docs/im-v1/message/events/receive)与[记录API](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table-record/create)。[自定义webhook机器人说明](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)明确它与能接收消息的应用机器人不是同一能力。

接入候选收件箱前，先用真实抖音/小红书各一条做小验证：保存后能否取回原始分享参数、同条去重是否稳定、账号权限是否覆盖。若服务会清理小红书必要参数，在备注保存原始分享文本或改用能完整保留文本的入口；不能仅凭“有API”就称接入完成。

默认定时只消费收件箱。用户明确授权具体账号/列表后，可选接入关注、点赞/收藏或指定博主新增检测，见 [可选学习提醒](learning-watch.md)；不能因普通讲解任务自动启用。登录过期、平台限制和运行机离线时可能需要用户协助；定时安排不保证无条件取得所有内容。

用户尚在讨论入口/频率时不要自行创建定时任务。入口、运行位置、频率/时间及交付位置确定后，使用宿主 automation 工具；写清只处理未完成条目、串行读取、使用缓存、失败记账与输出范围。不要用手写cron或raw RRULE替代宿主工具。发送到外部会话/邮件还需用户明确指定接收方和用途。
