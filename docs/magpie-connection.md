# 使用本机 Magpie

启动 `python magpie_app.py`，工作台会自动连接本机 Magpie，进入已配置的 AI 对话模式。主程序 app.py 保留原来的手动配置流程。也可以运行 `python magpie_app.py --check` 只验证实际连接。

本机接入地址从用户的 `.codex/config.toml` 中 magpie provider 读取，只允许回环地址；不修改该配置。认证只在内存使用，不复制进项目、命令行参数或报告。Magpie 必须正在运行并开启本地服务。

启动时读取实际模型列表；优先采用用户配置中实际可用的模型。若配置模型不在列表，则优先 auto/glm-5.3-flash，其次 auto/glm-5.2，否则选择列表第一项。可以通过 `--model <模型ID>` 明确指定，未知模型会拒绝启动。

此次实际验证：Responses 接口，auto/glm-5.3-flash，普通回复通过；get_project_capabilities 只读工具调用并返回后继续回复通过。未调用 CAD、未发送图纸或模型，不代表 SolidWorks 实机或生产验收。

连接证据：runtime/magpie-connection/connection-test.json。
