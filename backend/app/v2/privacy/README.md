# 隐私申请人工处理流程

用户提交申请只新增 `privacy_requests`，不删除任何资料。`pending → approved → processing → completed` 是审核和执行状态。`begin` 仅关闭账号访问或归档儿童；两者都不等于彻底删除。`completed` 表示按审定范围执行并复核，必须向用户说明依法或为其他家人权益保留的范围。

当前没有自动清理复杂家庭数据的功能。下面的人工步骤由有生产数据库、私有存储、供应商控制台和备份管理权限的运营人员执行。正式邮箱与服务器未定前，不应开放生产服务。不要将无权限执行的清理项填写成“已完成”。

## 命令与状态

在 backend 目录运行。URL 由已有秘密管理系统注入 `V2_PRIVACY_DATABASE_URL`，CLI 不读取 `.env`，也不输出登录标识、数据库凭据或 token。只允许 SQLite 或名为 `zhida_kids_v2_*` 的隔离数据库，要求当前发布迁移已完成。读取 `inspect` 的内容也须保存在受控工单中。

```sh
.venv/bin/python -B scripts/privacy_requests.py list --status pending
.venv/bin/python -B scripts/privacy_requests.py inspect 123
.venv/bin/python -B scripts/privacy_requests.py approve 123 --confirm-request-id 123 --operator op-1 --note '身份与处理范围已核验，工单PR-123'
.venv/bin/python -B scripts/privacy_requests.py begin 123 --confirm-request-id 123 --operator op-1 --note '已停止资料访问，进入人工清理，工单PR-123'
```

拒绝只能用于 `pending/approved`，并附可向申请人展示的原因。执行中的申请不能通过拒绝动作取消已发生的账号关闭/归档。

```sh
.venv/bin/python -B scripts/privacy_requests.py reject 123 --confirm-request-id 123 --operator op-1 --note '需先核验监护身份，请通过联系邮箱补充说明'
```

审核前通过可信登录/联系渠道核实本人；儿童申请核实监护权及家庭管理员身份，取得共享权益处理依据。不要要求用户发送微信密码、token 或孩子照片。CLI 的操作者权限由主机及数据库账号控制，不挂载为 HTTP 管理接口。

## 账号范围

`inspect` 列出本人仍活跃的家庭、是否需要交接管理员，以及各外键引用行数。账号 `begin` 会在一个数据库事务中：

1. 检查所有家庭。仍有其他成员而本人是最后管理员时拒绝，先通过正常成员管理接口指定另一管理员，再重试。
2. 将本人会员记录设为 `removed`，将指定本人为偏好来源的设置改回家庭模式；不删除共享孩子、衣物、计划或其他成员记录。
3. 撤销本人发出的邀请；独占家庭撤销全部旧邀请，避免注销后其他人凭旧邀请进入无管理员家庭。
4. 撤销本人全部政策同意；将 User 的微信标识替换为随机无身份标识，昵称设为“已注销用户”，写入 `closed_at`。所有此前 token 此后返回401。

User/Membership 行保留为外键 tombstone。不能依据 `created_by/actor_id` 删除家庭、衣物、穿搭或识别批次：创建者不等于数据独占者。独占家庭及其所有资料需要另行核实全家清理授权，不自动批量删除；审定保留或删除的结果写入工单。

继续人工清理账号独有信息：

- 清理本人昵称或微信标识在工单附件、日志、`mutation_receipts.response_body`、`wardrobe_operations.response`、推荐请求/结果、计划修订、反馈 `source_subject`、旧导入 `legacy_source_records.payload` 等历史 JSON 中的副本；保留其他成员相关内容时对本人字段去标识。
- 检查本人会员偏好 `preference_profiles.membership_id` 及 `owner_key`。经审定删除本人独有投影或清空样式/学习字段，避免旧偏好继续参与他人推荐；已保留的共享反馈事实也需去标识。
- 邀请记录、审计记录、来源记录等如有留存依据，记录期限并限制运营访问。不可变 ORM 事件不是法律留存的替代：经批准的清理通过受控数据库维护事务操作，记录前后数量和复核人。

## 儿童范围及数据库执行顺序

`begin` 在执行前重新核验申请人仍为该家庭管理员，然后写入儿童 `archived_at`。这会停止常规儿童资料入口访问；历史计划、快照、推荐和照片不会因此自动删除。

维护人员用 `inspect` 确定唯一 `family_id/child_id`，先在数据库副本演练，再在受控维护窗口处理该范围。所有 SQL 使用参数绑定和明确主键清单；保持外键检查开启。禁止 `DELETE ... WHERE created_by = ...` 或按默认儿童批量删除家庭。以下是实际处理对象和依赖顺序：

1. 暂停/取消涉及儿童的识别任务，等待正在执行的 worker 租约结束，确认没有供应商请求仍在写回。记录其 `intake_batches.default_child_id`、items、attempts、candidates；默认儿童不是整批衣物归属依据。
2. 建立该儿童的 `outfit_plans.id`、`outfit_plan_revisions.id`、`outfit_recommendations.id`、`preference_feedback_events.id` 清单，以及所有 `child_clothing` 关联。对JSON中的儿童ID/昵称/生日等再做搜索复核，不仅检查FK列。
3. 按审定范围处理 `preference_feedback_events`、`outfit_reservations`，再处理对应 `outfit_plan_revisions` 和 `outfit_plans`。这些行引用同一儿童；共享实物衣物及其他儿童的计划必须保留。
4. 处理该儿童的 `outfit_recommendations`、所有 `outfit_recommendation_requests.response` 中的副本、`wardrobe_operations.response`、`mutation_receipts.response_body`、`clothing_removals.owners` 等历史 JSON。清理旧导入 provenance 的儿童个人字段，保留可审计的无身份映射/摘要。FK清单不覆盖这些JSON副本。
5. 清理该儿童 `child_measurements`、`child_preference_settings`、`preference_profiles`，删除或终止 `child_clothing` 关联。保留其他儿童衣物关联与家庭实物 `clothing`。
6. 对 `intake_candidates.owners` 移除该儿童条目。若批次包含其他儿童的候选或已确认衣物，保留其余记录，只去标识相关儿童数据；经其他家人同意可重新指定批次默认儿童，否则将该批次归档/保持不可访问，并保留无身份儿童 tombstone 以维持FK。禁止将共享批次整批删除。
7. 对不再被保留共享候选/衣物使用的识别记录，按依赖顺序清理 candidate、attempt、item，最后 batch；`Candidate.attempt_id` 和 `Candidate.confirmed_garment_id` 必须先核对。候选与已确认的衣物反向引用需要先解除或保留tombstone。
8. 儿童主行被 `privacy_requests.child_id` 和可能保留的批次引用，不必硬删主行。清空昵称、生日、年龄记录日、年龄、肤色等个人字段，昵称改为“已删除档案”，保留 `archived_at` 与无身份主键。审计申请与关联字段保留依据单独记录。

每一步先用等价 `SELECT` 核对行数，给出包含目标ID的清单并由第二人审核，再在事务中执行，最后复核外键和其他家人数据。复杂JSON更新需逐字段维护脚本；本版本不提供未经审核的通用递归删除器。数据库字段清空/软归档不足以证明图片、日志或备份已清理。

0007新增的识别额度账本 `recognition_reservations` 引用 `recognition_attempts`，私有图片大小账本 `media_asset_sizes` 引用 `media_assets`。MySQL外键会级联清理这些关联账本；SQLite或关闭外键检查的维护环境应显式清理并复核，避免留下孤儿计数。家庭日用量不包含个人内容，不因注销某人重置，以免破坏其他成员的额度控制。

## 私有图片、供应商和备份

数据库清理前记录可能涉及的 media_assets 主键和 object_key，在受控工单里保存清理清单。用全库保留引用核查 `clothing.asset_id`、`intake_items.asset_id`，并搜索保留 JSON 内的图片/asset 引用。图片按家庭去重，不能因为原上传者或某个默认孩子被删除就删图。

只有确认无保留引用的对象才可删除：按私有存储实现删除原图和衍生缩略图，防止路径越界，不公开目录；数据库与对象存储不同事务，采用工单清单逐项记录成功/重试，再移除无引用 media_assets。与其他家人共享的衣物图片保留并明确理由。相关孤儿回收命令仅处理无引用对象；执行前先 dry-run，复核后 apply。

核实实际模型/天气供应商和运营日志的存储政策、请求日志及删除渠道。供应商不能即时清理时保留申请工单，记录具体可实现的措施和期限，不填写已删除。

备份按运营批准的保留期处理，记录每份备份到期日及访问限制。恢复旧备份后必须先重放本工单去标识/删除清单，再开放服务，避免账号或儿童资料重新出现。不能为单个申请直接销毁仍承载其他家人恢复需要的备份。

## 完成与证据

复核人确认该申请范围的数据库、无引用图片、供应商及日志处理和备份安排已完成/具备明确保留依据，验证旧账号token返回401、其他成员保留资料正常，并将保留范围告知申请人。记录证据路径或工单编号，不在证据或用户说明中包含凭据。

制作UTF-8 JSON文件（将示例内容替换为真实处理记录，五项不可为空）：

```json
{
  "database": "PR-123：去标识字段、目标ID、清理行数、检查结果和维护事务编号",
  "storage": "PR-123：删除对象/缩略图清单；共享保留对象及依据；供应商核查记录",
  "backups": "PR-123：备份期限、限制访问、恢复重放清单和日志留存依据",
  "shared_boundary": "PR-123：其他成员保留范围与二次验收、向申请人的告知记录",
  "verified_by": "复核人op-2及PR-123复核记录"
}
```

```sh
.venv/bin/python -B scripts/privacy_requests.py complete 123 --confirm-request-id 123 --operator op-1 --note '已关闭账号并清理个人标识；为其他家庭成员保留共享衣物和历史计划，备份按告知期限到期清理' --evidence-file /受控工单/PR-123-evidence.json
.venv/bin/python -B scripts/privacy_requests.py inspect 123
```

CLI会拒绝缺少五项证据的删除申请完成动作，记录不可变审核事件。它不能替代维护人员对证据真实性的责任。反馈申请可在核实反馈已处理后完成，不要求删除证据。
