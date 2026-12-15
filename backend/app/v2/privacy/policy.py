from app.v2.core.privacy_identity import privacy_contact_valid, privacy_operator_complete


POLICY_VERSION = '2026-10-07'


def policy(settings):
    operator = getattr(settings, 'privacy_operator', '').strip(' ')
    contact = getattr(settings, 'privacy_contact_email', '').strip(' ')
    names = {'ark': '火山引擎 Ark（豆包模型服务）', 'qwen': '阿里云百炼（通义模型服务）'}
    recognition = names.get(getattr(settings, 'recognition_provider', 'disabled'))
    outfits = names.get(getattr(settings, 'outfit_provider', 'disabled'))
    recognition_body = (f'经你主动提交识别，处理后的衣物图片及识别指令发送至{recognition}以提取衣物属性，不附带儿童档案或微信标识。识别结果请由家长核对。'
                        if recognition else '当前未启用第三方识别，衣物属性可手动填写。')
    outfits_body = (f'穿搭建议启用了{outfits}，接收穿着场景、风格、衣物类别/颜色/图案/厚薄及候选衣物编号；不向搭配服务发送孩子昵称、生日、微信标识、位置或照片。'
                    if outfits else '当前未启用第三方搭配，穿搭建议使用服务端规则。')
    return {
        'version': getattr(settings, 'privacy_policy_version', POLICY_VERSION),
        'operator': operator,
        'contact_email': contact,
        'ready': privacy_operator_complete(operator) and privacy_contact_valid(
            contact, allow_test_domains=getattr(settings, 'env', None) == 'test'),
        'sections': [
            {'title': '收集的信息与用途', 'body': '为提供儿童衣橱、穿搭和家庭协作服务，我们保存微信登录标识、你设置的昵称、家庭成员关系、孩子昵称、年龄或生日、衣物信息、合身关系、穿衣偏好、穿搭记录以及同意和申请处理记录。儿童生日可用年龄代替，身高、体重、测量日期和肤色为选填；现有穿搭规则不依据肤色计算建议。本服务由家长或监护人使用，儿童无需自行注册。录入前请分别同意用户政策，并确认你是监护人或已取得监护人授权。不满十四周岁儿童的个人信息属于敏感个人信息，泄露可能暴露儿童身份关联、身体状况或家庭活动信息；本政策中与儿童有关的内容构成专门保护规则。请只填写服务所需的信息。'},
            {'title': '家庭共享', 'body': '家庭资料在你主动创建家庭、接受邀请或邀请成员后，按管理员、编辑者和查看者权限共享。成员显示名、儿童档案、衣物、偏好和历史方案可能对家庭授权成员可见，历史方案中保存的位置及天气快照也在此范围内。查看者可读取获准资料，编辑者可进行相应编辑，管理员可管理成员并提交家庭儿童资料删除申请。邀请前请确认对方身份和权限；移除成员会停止其后续访问，但无法撤回其已截图、下载或记录的内容。'},
            {'title': '位置与天气', 'body': '未手动选择城市时，进入穿搭首页可能请求微信的前台定位。已授权时取得经纬度，将所选城市或查询用位置发送至和风天气查询目标日期预报，为穿搭提供参考。你可以拒绝定位并手动选择城市，也可使用家庭备用城市；天气未知时请家长核对适宜性。保存穿搭方案时，城市、经纬度和天气快照可能随方案历史保留，并向家庭授权成员展示。本版本不持续后台追踪位置，你可在微信权限设置调整定位授权。'},
            {'title': '衣物照片与第三方服务', 'body': '仅在你主动拍照或从相册选取时接收选定的衣物图片，不读取全部相册；你也可以不上传照片，手动填写衣物属性。上传图片经格式检查和重新编码，去除图片元数据后保存于私有存储；访问图片需登录并具有对应家庭权限。' + recognition_body + outfits_body + '请只上传衣物，不上传孩子照片、人脸或其他无关个人信息，并检查背景是否展示住址等信息；去除元数据不能移除图片内容中的信息。运营者需核实所用服务商主体、联系方式、接收信息、保存及删除安排，并在正式隐私指引中保持一致。'},
            {'title': '同意、撤回和删除申请', 'body': '你可以在隐私设置查看当前政策、撤回同意、提交账号注销或儿童资料删除申请并查看状态。撤回后账号停止访问家庭资料，小程序退出登录并清理本机账号缓存；这一步不会即时清空云端数据库和图片，也不免除运营者依法处理的删除义务。运营者需人工核验相关个人和儿童资料、共享权益及合法留存范围并处理，不能将再次提交申请作为履行撤回后删除义务的唯一条件。提交或归档不代表已删除，处理结果以实际清理及说明为准。共享衣物和其他家人的记录需要分别核对，最后一位家庭管理员需先处理管理权交接。政策版本更新后，需要重新阅读并确认相应同意才能继续家庭资料功能。'},
            {'title': '存储与联系', 'body': '资料保存于限制访问权限的数据库及私有存储中。用于弱网恢复的草稿、待确认操作标识、已选城市和部分图片会存在本机；退出登录或撤回同意时，应用清理当前账号缓存并尝试清理记录的本地图片，微信系统缓存或自行导出的副本可能仍需另行处理。资料按相应功能所必要的期限保存；具体期限及备份、供应商保留和删除安排需由运营者核实并告知。删除处理需核查数据库、图片、识别结果、历史快照及备份。依法需保留或技术上难以立即删除的内容，须限制处理并说明依据及后续措施；其他成员仍有权使用的共享资料需核对并说明保留范围。你可通过上述联系邮箱请求查阅、复制、更正、删除个人或儿童资料、要求解释处理规则，或咨询和投诉；无管理员权限的监护人也可使用此渠道。运营主体姓名或名称与联系邮箱尚未配置完成时，政策未就绪，不能开放正式服务。'},
        ],
    }


def enforcement_enabled(settings):
    # Test fixtures remain opt-in; development and production enforce by default.
    value = getattr(settings, 'privacy_enforce', None)
    return value if value is not None else settings.env != 'test'
