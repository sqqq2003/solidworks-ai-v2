"""Start the current workbench with the user's local Magpie connection."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parent
sys.path[:0]=[str(ROOT/'src'),str(ROOT)]


def main(argv=None):
    parser=argparse.ArgumentParser(description='使用本机 Magpie 启动 SolidWorks AI')
    parser.add_argument('--model',help='Magpie 模型 ID；默认从实际列表选择')
    parser.add_argument('--check',action='store_true',help='只发一条连接测试，不打开 CAD 或界面')
    args=parser.parse_args(argv)
    from app_logging import bootstrap,configure_utf8_streams
    configure_utf8_streams();journal=bootstrap(ROOT,'magpie-launcher')
    from ai_assistant import AssistantSession,AssistantError
    from ai_assistant.magpie import load_magpie_config
    try:
        config=load_magpie_config(model=args.model)
        if args.check:
            from dataclasses import replace
            reply=AssistantSession(replace(config,enable_tools=False,max_output_tokens=256)).chat('连接测试，请只回复 MAGPIE_OK。')
            if not reply.get('text') or reply.get('incomplete'):raise AssistantError('Magpie 未返回完整文本。')
            print(json.dumps({'status':'connected',**config.public_status(),'connection_verified':True,'cad_executed':False},ensure_ascii=False))
            return 0
        import tkinter as tk
        from desktop_ui import Workbench
        root=tk.Tk();view=Workbench(root)
        view.ai_session=AssistantSession(config)
        view.ai_status.set('Magpie · '+config.model)
        view.status.set('已载入本机 Magpie · '+config.model+' · 可直接发送消息')
        journal.record('magpie_config_loaded',model=config.model,protocol=config.protocol)
        root.mainloop();return 0
    except AssistantError as error:
        print(json.dumps({'status':'failed','error':str(error),'cad_executed':False},ensure_ascii=False))
        return 1


if __name__=='__main__':raise SystemExit(main())
