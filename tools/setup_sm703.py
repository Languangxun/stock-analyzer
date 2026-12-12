# -*- coding: utf-8 -*-
"""把自带 sm703 GGUF 导入本机 Ollama（模型名 sm703:latest）。

sm703 是本项目 AI 侧栏的本地小模型（DeepSeek-R1-Distill-Qwen 1.8B
微调，Q4_K_M GGUF 约 1.1GB）。权重超 GitHub 单文件 100MB 上限且属
sm70x 私有模型，不入 git；本体放在仓库内 models/sm703/（gitignored，
随项目在本机自带），本脚本负责把它导入 Ollama：

    python tools/setup_sm703.py            # 导入并验证
    python tools/setup_sm703.py --dry-run  # 只检查 GGUF 位置与计划

GGUF 查找顺序：<仓库>/models/sm703/*.gguf → ~/桌面/sm703/deploy/
→ ~/Desktop/sm703/deploy/。导入后 GUI 里在「Ollama备选」接口下选
sm703:latest（或裸名，路由会自动命中本地 Ollama）。
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_gguf():
    pats = [
        os.path.join(ROOT, "models", "sm703", "*.gguf"),
        os.path.expanduser("~/桌面/sm703/deploy/*.gguf"),
        os.path.expanduser("~/Desktop/sm703/deploy/*.gguf"),
    ]
    for pat in pats:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


def ollama_has_sm703():
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://localhost:11434/api/tags",
                         timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None      # 连不上（服务未起）
    names = [m.get("name") for m in data.get("models") or []]
    return "sm703:latest" in names


def main():
    dry = "--dry-run" in sys.argv
    gguf = find_gguf()
    if not gguf:
        print("未找到 sm703 GGUF。放到以下任一位置后重跑：")
        print(f"  {os.path.join(ROOT, 'models', 'sm703', 'sm703-q4_k_m.gguf')}")
        print("  ~/桌面/sm703/deploy/sm703-q4_k_m.gguf")
        return 2
    print(f"GGUF: {gguf} ({os.path.getsize(gguf) / 1e9:.2f} GB)")
    if dry:
        print("dry-run：找到 GGUF，未执行导入。")
        return 0
    ollama = shutil.which("ollama")
    if not ollama:
        print("未找到 ollama 命令，请先安装 Ollama 后重跑本脚本。")
        return 2
    mf_src = os.path.join(ROOT, "tools", "Modelfile.sm703")
    with open(mf_src, encoding="utf-8") as f:
        mf = f.read()
    lines = [f"FROM {gguf}" if ln.startswith("FROM ")
             else ln for ln in mf.splitlines()]
    with tempfile.NamedTemporaryFile(
            "w", suffix=".modelfile", delete=False,
            encoding="utf-8") as tf:
        tf.write("\n".join(lines))
        tmp = tf.name
    try:
        print("正在导入到 Ollama（ollama create sm703）...")
        r = subprocess.run([ollama, "create", "sm703", "-f", tmp])
        if r.returncode != 0:
            print("导入失败，请看上方 ollama 输出。")
            return 1
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    ok = ollama_has_sm703()
    if ok is None:
        print("导入完成，但连不上 http://localhost:11434——"
              "请先启动服务：ollama serve")
        return 3
    print("验证：sm703:latest" + (" 已就绪。" if ok else " 未出现在模型列表！"))
    print("GUI 用法：AI 侧栏模型选「Ollama备选/sm703:latest」，"
          "或填裸名 sm703:latest（会自动路由到本地 Ollama）。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
