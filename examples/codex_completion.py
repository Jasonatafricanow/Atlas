"""Adapter for MR-Mem's existing command compiler protocol (stdin -> JSON stdout)."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from atlas.codex_cli import CodexCli

if __name__=='__main__':
    sys.stdin.reconfigure(encoding='utf-8',errors='strict')
    sys.stdout.reconfigure(encoding='utf-8',errors='strict')
    p=argparse.ArgumentParser();p.add_argument('--state-dir',type=Path,required=True)
    args=p.parse_args()
    prompt=sys.stdin.read()
    if prompt.startswith('You are used here only as a text-to-JSON compiler.'):
        prompt=prompt.replace('Answer with the JSON only.\n\n','Preserve the native response format, including any required STOP markers.\n\n',1)
    try:print(CodexCli(args.state_dir).complete(prompt))
    except (OSError,ValueError) as error:print(str(error),file=sys.stderr);sys.exit(1)
