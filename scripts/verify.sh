#!/bin/bash
# 项目验证入口：lint + 全量测试，一条命令出结论。
#
# 为什么不用 `ruff check --fix && ruff check`：
#   ruff 的 --fix 会写缓存，紧随其后的第二次 check 可能复用**修复前**的快照，
#   打印出已不存在的报错（"Found N errors"），造成假阳性。
#   经验证：nba-betting 2026-11-28 就是这么误报了 4 个 error，实际为 0。
#
# 规则：
#   1. lint 复检一律带 --no-cache（--fix 之后必须清缓存再复检）
#   2. 本机 python3 是 3.14 framework build，管道下 stdout 会被吞
#      → 本机用 /usr/bin/python3（3.9），不要接管道，输出写文件再 cat
#   3. 解释器可覆盖：PYTHON 环境变量优先，CI 里用系统 python3
#
# 用法：
#   bash scripts/verify.sh            # lint + 全部测试
#   bash scripts/verify.sh --lint     # 只 lint
#   bash scripts/verify.sh --tests    # 只跑测试
#   PYTHON=python3.12 bash scripts/verify.sh   # 指定解释器

set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

# 解释器选择：本机默认 /usr/bin/python3（3.9，避免 3.14 的 stdout 管道吞输出问题）；
# CI / 其他环境用 PYTHON 环境变量覆盖。
if [ -n "${PYTHON:-}" ]; then
    PY="$PYTHON"
elif [ -x /usr/bin/python3 ]; then
    PY=/usr/bin/python3
else
    PY=python3
fi
LOG_DIR=$(mktemp -d /tmp/nba-verify.XXXXXX)
RUN_LINT=1
RUN_TESTS=1

for arg in "$@"; do
    case "$arg" in
        --lint)  RUN_TESTS=0 ;;
        --tests) RUN_LINT=0 ;;
        *) echo "未知参数: $arg"; exit 2 ;;
    esac
done

FAILED=0

if [ "$RUN_LINT" = "1" ]; then
    echo "=== [1/2] ruff lint (--no-cache) ==="
    rm -rf .ruff_cache
    "$PY" -m ruff check backend/ tests/ --no-cache > "$LOG_DIR/ruff.log" 2>&1
    RUFF_EXIT=$?
    cat "$LOG_DIR/ruff.log"
    if [ "$RUFF_EXIT" -ne 0 ]; then
        echo "❌ lint 失败 (exit=$RUFF_EXIT)"
        FAILED=1
    else
        echo "✅ lint 通过 (exit=0)"
    fi
    echo
fi

if [ "$RUN_TESTS" = "1" ]; then
    echo "=== [2/2] pytest 全量测试 ==="
    "$PY" -m pytest tests/ -q > "$LOG_DIR/pytest.log" 2>&1
    PYTEST_EXIT=$?
    tail -5 "$LOG_DIR/pytest.log"
    if [ "$PYTEST_EXIT" -ne 0 ]; then
        echo "❌ 测试失败 (exit=$PYTEST_EXIT)"
        FAILED=1
    else
        echo "✅ 测试通过 (exit=0)"
    fi
    echo
fi

rm -rf "$LOG_DIR"

if [ "$FAILED" -ne 0 ]; then
    echo "=== 验证结论：不通过 ==="
    exit 1
fi

echo "=== 验证结论：全部通过 ==="
exit 0
