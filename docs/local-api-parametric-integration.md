# 本地 API 与参数化建模接入

工作目录：C:/Users/yue/Documents/Qoder/2026-11-05/a0ac2fb5/solidworks-ai-v2。

启动 `python app.py`。主界面“AI 连接”可配置协议、地址、模型和密钥；支持 Responses、Chat Completions、Anthropic、Gemini。未迁移或导出任何密钥；真实连接需使用用户本机配置。

主导航“参数化建模”：导入规则 → 计算参数与依赖 → 读取模型尺寸/新建零件 → 绑定尺寸 → 生成变更预览 → 确认并执行副本。示例规则为 examples/function-block.json 和 examples/function-roller.json；它们是合成示例，不是用户机器生产尺寸。

已有模型仅支持独立 SLDPRT 的已确认线性尺寸绑定；整机配合联动仍需独立验收。所有原生操作仍经过会话归属、串行执行、持久化回执、检查点和回滚保护。外部 API 与 AI 对话只能预览新参数规则，不授予自动原生写入或生产放行权限。

## 外部工具 API

`python work/ai_gateway.py --transport stdio --workspace <工作目录>`。
HTTP 模式另加 `--transport http`，只绑定本机回环地址，使用本机 SOLIDWORKS_AI_TOKEN（至少 32 位 ASCII）。不得把密钥写进日志或提交。

新增工具 solidworks_preview_parameters，参数示例：

```json
{"rules":"examples/function-block.json","length":80,"width":30,"height":10,"inputs":{}}
```

HTTP 仍使用 GET /v1/tools、POST /v1/tools/call；POST 对象为 name 与 arguments。rules 必须是工作目录内的相对路径。返回参数来源、依赖、待确认项和规则哈希，不启动 SolidWorks。
AI 对话增加 preview_parametric_functions 只读公式工具。

## 接入来源与保护

复用已验证开发基线 695649888f87cacb184ea673b3fd1157daaa9e0d，以及 feat/function-parametric-workflow 的参数工作流。旧本地版本缺少其会话、检查点、建模和界面依赖，已一并补齐；保留本地 Gemini/Qoder 的参数来源、UTF-8、错误提示及回归修复。
接入前被修改文件备份与来源记录在 runtime/parametric-integration。没有覆盖原始 CAD，没有推送远程。
模拟回归和 Tk 界面测试不等于 SolidWorks 实机或生产验收。
