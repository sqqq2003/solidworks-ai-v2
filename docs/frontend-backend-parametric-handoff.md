# 前后端对接约定

本地 API 和函数参数化建模已接入，Qoder 可继续优化前端。请保留以下入口，不用旧 dev/cloud-ai 文件覆盖本地新增模块。

- AI 服务配置：ai_assistant.AIConfig / AssistantSession；主界面 configure_ai。Responses、Chat Completions、Anthropic、Gemini 配置走同一校验接口；密钥不进报告、对话或持久化源码。
- 参数窗口：parametric_modeling_ui.open_parametric_modeling(parent, on_message)。参数计算：parametric_workspace.preview_parameters；额外输入使用 input_values，不能覆盖长宽高。
- 外部工具：ai_gateway.Gateway.call('solidworks_preview_parameters', arguments)，rules 为工作目录相对路径，length/width/height 为 mm，inputs 为额外输入对象。结果含规则哈希、参数来源和待确认项，不执行 CAD。
- AI 对话公式工具：preview_parametric_functions；只接收受限 JSON，不执行 Python、文件读取或 CAD 写入。
- 真实尺寸读取、绑定、审核和副本改型复用 parametric_functions.api / workflow；不要由界面直接绕过回执、STA、串行锁、检查点或审核哈希。
- 任何参数、规则、绑定、源码发生变化，都应使原审核失效并提示重新审核。这是安全门槛，不应通过缓存旧哈希规避。
- 前端应保留“AI 连接”“参数化建模”“设置”“运行记录”入口的可见性，且切换输入时失效旧预览和执行确认。

测试结果见 runtime/parametric-integration。affected/result.json 是当前接入受影响测试结果；snapshot-regression 是固定源码副本的完整回归，snapshot-sha256.json 记录其实际文件版本。固定副本通过不能自动证明 Qoder 后续前端改动已通过。

当前为本地工作树接入，没有提交或推送；新模块尚为未跟踪文件，打包/提交时必须显式包含，不可仅传原 Gemini 补丁。
