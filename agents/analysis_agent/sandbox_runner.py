"""run_python의 자식 프로세스에서 도는 실행기. 부모(sandbox.py)가 stdin으로 JSON을 넘긴다.

입력: {"code": str, "data": {data_id: parquet 경로}, "save_dir": str}
사용자 코드에서 쓸 수 있는 것: pd, np, stats(scipy.stats), load(data_id), save(df, "설명"), print
출력: 사용자 코드의 stdout. 마지막 줄에 저장 목록 마커(__SAVED__ JSON)를 붙인다.
"""
import io
import json
import sys
import traceback


def main() -> None:
    # python -I 는 PYTHONIOENCODING을 무시한다 → Windows 코드페이지 대신 UTF-8로 고정
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    payload = json.loads(sys.stdin.read())
    import numpy as np
    import pandas as pd
    from scipy import stats

    data_paths: dict[str, str] = payload["data"]
    save_dir: str = payload["save_dir"]
    saved: list[dict] = []

    def load(data_id: str) -> pd.DataFrame:
        if data_id not in data_paths:
            raise KeyError(f"없는 data_id: {data_id}. 사용 가능: {', '.join(data_paths) or '(없음)'}")
        return pd.read_parquet(data_paths[data_id])

    def save(df, description: str = "") -> str:
        if not isinstance(df, pd.DataFrame):
            raise TypeError("save()에는 DataFrame만 넣을 수 있다")
        name = f"saved_{len(saved) + 1}"
        df.to_parquet(f"{save_dir}/{name}.parquet", index=False)
        saved.append({"name": name, "description": str(description)[:200], "rows": len(df)})
        return name

    pd.set_option("display.width", 160)
    pd.set_option("display.max_columns", 30)
    pd.set_option("display.max_rows", 60)
    env = {"pd": pd, "np": np, "stats": stats, "load": load, "save": save, "__name__": "__analysis__"}
    out = io.StringIO()
    real_stdout = sys.stdout
    sys.stdout = out
    error = ""
    try:
        exec(compile(payload["code"], "<analysis>", "exec"), env)  # noqa: S102 - AST 검사를 통과한 코드만 온다
    except Exception:  # noqa: BLE001
        tb = traceback.format_exc().splitlines()
        error = "\n".join(line for line in tb if "sandbox_runner" not in line)[-1500:]
    finally:
        sys.stdout = real_stdout
    print(out.getvalue(), end="")
    if error:
        print(f"\n__ERROR__\n{error}")
    print("\n__SAVED__" + json.dumps(saved, ensure_ascii=False))


if __name__ == "__main__":
    main()
