# SolidWorks AI V2 — Stdio MCP Server 接入指南

`src/sw_mcp_server.py` 基于 Python 标准库实现零第三方依赖的 JSON-RPC 2.0 Stdio MCP Server，同时兼容换行 JSON 与 `Content-Length` 帧。

## 推荐统一 Python 环境

请使用已同时安装 `ezdxf`、`tkinter`、`Pillow`、`matplotlib`、`openpyxl` 与 `pywin32` 的统一 Python（可通过 `python -X utf8 work/project.py doctor` 验证 `"single_python_unified": true`）。

在运行以下命令前，请先确认 SolidWorks 路径与工作区根目录（例如 `C:\Users\yue\Documents\Qoder\2026-11-05\a0ac2fb5\solidworks-ai-v2`）。

## Antigravity / Cursor / Claude Desktop 配置示例

将以下配置加入客户端的 MCP `mcpServers` 配置（注意将 `command` 替换为你的统一 Python 绝对路径，如 `python` 或 `C:\\Users\\yue\\miniconda3\\python.exe`）：

```json
{
  "mcpServers": {
    "solidworks-ai-v2": {
      "command": "C:\\Users\\yue\\miniconda3\\python.exe",
      "args": [
        "-X",
        "utf8",
        "work/project.py",
        "mcp-server"
      ],
      "cwd": "C:\\Users\\yue\\Documents\\Qoder\\2026-11-05\\a0ac2fb5\\solidworks-ai-v2"
    }
  }
}
```

## 暴露能力一览

### MCP Tools (9)
- `sw_doctor`：只读诊断 Python、SolidWorks 安装与 Chutu 模板状态
- `craft_get_config`：读取工艺中心设置并执行本厂折弯规则精确匹配
- `generate_five_sheets`：生成公司五张套图（钣金/方管/明细/总图/三视图）及五页合订本 PDF
- `export_assembly_laser_dxfs`：遍历总装按板厚导出激光 DXF 与拓扑闭合检查
- `export_excel_summary`：导出四页带公式 Excel 汇总表
- `batch_custom_properties`：只读读取或副本安全写入并重开核验自定义属性
- `audit_drawing_visual`：对图纸导出目录执行确定性视觉与 DXF 文字/边界自检
- `build_workshop_package`：自动收集并打包带 SHA256 校验的车间交付包
- `run_full_delivery`：一键全链路交付（激光分厚DXF -> 真钣金五张套图/合订本PDF -> Excel汇总 -> 视觉自检 -> 车间交付包）

### MCP Resources (2)
- `solidworks://craft-config`：当前生效的本厂折弯规则与导出默认配置
- `solidworks://capabilities`：系统工程能力与安全边界声明
