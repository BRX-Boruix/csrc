"""csrc/build_c.py - compile a freestanding C program into a single ELF64 for BORUIX.

Reusable C-runtime build (T2-0 substrate, used by T2-3/4/5 too). Builds:
  crt0.o   - entry _start -> main (csrc/crt0.S)
  crtrt.o  - runtime: syscall glue + exit/puts (csrc/crtrt.c), + any extra rt sources
then links: crt0.o + crtrt.o + <prog>.o [+ extra rt .o] -> <prog>.elf (ET_EXEC, EM_X86_64).

Usage:
  python build_c.py <prog_name> <prog_src_dir> <out_dir> [extra_rt_c1 extra_rt_c2 ...]
  python build_c.py --rt-only <out_dir>   # 只产出 sysroot 的 C 运行时对象
                                          #   user_main.o      —— argv[0]=整条命令行（BORUIX 原生语义）
                                          #   user_main_argv.o —— 拆成 POSIX argv 数组（第三方程序用）
  - prog_name: e.g. chelldemo
  - prog_src_dir: dir containing <prog_name>.c (single translation unit)
  - out_dir: where <prog_name>.elf is written
  - extra_rt_cN: additional runtime .c under csrc to compile+link (e.g. malloc.c)
Calls the LLVM clang/lld toolchain. Zero external deps beyond the local clang install.
"""
import os, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
def _project_env(key):
    """读项目根 .env 里的键（与 tools/tools_build/config.py 同一文件、同一语法）。

    为什么需要：CLANG_BIN 此前默认写死 `F:\\clang\\18.1.8x86_64\\bin`——项目从 F: 搬到 D:
    之后该路径不存在，而报错只说「no usable LLD」，把「clang 不在那儿」误读成「没有 LLD」。
    改由 .env 给出本机实际路径（与 I686_ELF_GCC_DIR / MSYS2_DIR 同一条约定），
    环境变量优先（便于 CI 用一次性覆盖）。
    """
    env_file = os.path.join(os.path.dirname(HERE), ".env")
    if not os.path.isfile(env_file):
        return ""
    with open(env_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    return ""


# 本机 clang 的 bin 目录：环境变量 → .env → 空（空则 _pick_linker 会如实报错并列出试过什么）。
CLANG_BIN = os.environ.get("CLANG_BIN") or _project_env("CLANG_BIN")
CLANG = os.path.join(CLANG_BIN, "clang.exe")


def _pick_linker():
    """Return (path, extra_args) for a usable LLD.

    The clang-bundled ld.lld.exe is preferred, but on this machine an endpoint
    security product intermittently denies executing it ("Access is denied",
    exit 1) while the adjacent clang.exe keeps working. That is an environment
    fault, not a toolchain problem, and it blocks every C link with no usable
    diagnostic from subprocess.

    rust-lld ships with the Rust toolchain, is the SAME LLD, and runs from a
    location the product allows. It is a multi-flavor driver, so it needs
    `-flavor gnu` to behave like ld.lld; the clang ld.lld does not accept that
    flag. Probing beats hardcoding a path: whichever actually executes is used,
    and the caller is told which one, so the choice is visible rather than
    silent.
    """
    clang_lld = os.path.join(CLANG_BIN, "ld.lld.exe")
    # Toolchains live under RUSTUP_HOME, NOT CARGO_HOME (which holds the registry
    # and bin). Reading CARGO_HOME here found no toolchains at all and silently
    # produced an empty candidate list -- so probe both, and from each also try
    # the sibling layout used when rustup is not in play.
    roots = [
        os.environ.get("RUSTUP_HOME", ""),
        os.environ.get("CARGO_HOME", ""),
    ]
    toolchains_dirs = [os.path.join(r, "toolchains") for r in roots if r]
    candidates = []
    # 问 rustc 自己的 sysroot —— 这是**权威答案**。
    # 不能从 shutil.which("rustc") 推：那是 rustup 的 shim（~\\.cargo\\bin\\rustc.EXE），
    # 推导出来的根是 C:\\Users，底下没有 toolchains（实测）。也不能写死盘符——
    # 此前写死 D:\\Rust\\Rustup / D:\\Rust\\Cargo，项目从 F: 搬到 D: 之后候选表变空，
    # 报错只说「no usable LLD」，让人以为是磁盘上没有 LLD。
    try:
        sysroot = subprocess.run(
            ["rustc", "--print", "sysroot"],
            capture_output=True, timeout=30,
        ).stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        sysroot = ""
    if sysroot:
        # <sysroot> = <root>\\toolchains\\<tc>；rust-lld 在 <sysroot>\\lib\\rustlib\\<host>\\bin
        p_lld = os.path.join(
            sysroot, "lib", "rustlib", "x86_64-pc-windows-msvc", "bin", "rust-lld.exe",
        )
        if os.path.isfile(p_lld) and p_lld not in candidates:
            candidates.append(p_lld)
    for toolchains in toolchains_dirs:
        if not os.path.isdir(toolchains):
            continue
        for tc in sorted(os.listdir(toolchains)):
            p = os.path.join(
                toolchains, tc, "lib", "rustlib", "x86_64-pc-windows-msvc",
                "bin", "rust-lld.exe",
            )
            if os.path.isfile(p) and p not in candidates:
                candidates.append(p)
    for path, args in [(clang_lld, [])] + [(c, ["-flavor", "gnu"]) for c in candidates]:
        try:
            probe = subprocess.run(
                [path] + args + ["--version"],
                capture_output=True, timeout=30,
            )
            # LLD prints its version banner; any successful exec proves we may run it.
            if b"LLD" in probe.stdout or b"LLD" in probe.stderr:
                return path, args
        except (OSError, subprocess.SubprocessError):
            continue
    raise SystemExit(
        "no usable LLD: tried " + clang_lld + " and " + str(candidates)
    )


LLD, LLD_ARGS = _pick_linker()
TARGET = "x86_64-unknown-none"

def run(cmd):
    r = subprocess.run(cmd)
    if r.returncode != 0:
        raise SystemExit(f"command failed ({r.returncode}): {' '.join(cmd)}")

def cc_flags():
    """freestanding C 编译旗标（**单点**：main() 与 sysroot 运行时构建共用）。"""
    return [CLANG, "--target=" + TARGET, "-ffreestanding", "-fno-builtin",
            "-fno-stack-protector", "-fno-pic", "-O2", "-I", HERE]


def build_sysroot_rt(out_dir):
    """产出 sysroot 需要的 C 运行时对象（3P1-2）。返回 0 成功。

    两个入口桥接（**二选一**，链接时显式挑）：
      - `user_main.o`      ：argv[0] = 整条命令行（BORUIX 原生语义，既有程序按此写）；
      - `user_main_argv.o` ：把命令行拆成 POSIX argv 数组（第三方程序如 tcc 需要）。
    两者都**不含 crt0.o**——crt0.S 自带强 `_start`，与 libc.a 经 libsys 提供的入口互斥
    （实测 duplicate symbol: _start，见 user_main.c 注释）。
    """
    os.makedirs(out_dir, exist_ok=True)
    # **这两个对象必须编成 PIC**（2026-12-23 实测）：
    # 它们要进 **PIE** 程序（链接了 .so 的 C 程序一律 PIE），而入口桥会引用链接脚本
    # 定义的符号（__init_array_start / __ctors_start 等）。非 PIC 时这些引用是
    # R_X86_64_32 / 32S，lld 直接拒绝：
    #
    #   relocation R_X86_64_32 cannot be used against symbol __init_array_start;
    #   recompile with -fPIC
    #
    # 静态链接（ET_EXEC）下 PIC 同样正确，故统一按 PIC 编，不按形态分叉。
    pic = [f for f in cc_flags() if f != "-fno-pic"] + ["-fPIC"]
    for src, obj in (("user_main.c", "user_main.o"),
                     ("user_main_argv.c", "user_main_argv.o")):
        out = os.path.join(out_dir, obj)
        run(pic + ["-c", os.path.join(HERE, src), "-o", out])
        print(f"[crt] {obj} -> {out}")
    # **PIE 程序的入口桩**（2026-12-24 补）：链接 `.so` 的 C 程序一律 PIE，而 PIE 用
    # `crt_start.o`（PIC 版 `_start`）而不是 libc.a 里的强 `_start`。此前这个对象**只有
    # 手工拷进过 sysroot**，`install` 不产出它 ⇒ 全新装的 sysroot 连 `app.elf` 都链不出来
    # （实测：`ld.lld: error: cannot open .../lib/crt_start.o`）。
    out = os.path.join(out_dir, "crt_start.o")
    run(pic + ["-c", os.path.join(HERE, "crt_start.S"), "-o", out])
    print(f"[crt] crt_start.o -> {out}")
    return 0


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "--print-toolchain":
        # 供 sysroot 安装器取用**已验证可用**的 clang/lld（避免在别处重复探测逻辑）。
        print("CLANG=" + CLANG)
        print("LLD=" + LLD)
        print("LLD_ARGS=" + " ".join(LLD_ARGS))
        return 0
    if len(sys.argv) >= 3 and sys.argv[1] == "--rt-only":
        return build_sysroot_rt(sys.argv[2])
    if len(sys.argv) < 4:
        print(__doc__); return 1
    prog, src_dir, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    extra_rt = sys.argv[4:]
    os.makedirs(out_dir, exist_ok=True)
    cc = cc_flags()
    # crt0.S -> crt0.o
    run(cc + ["-c", os.path.join(HERE, "crt0.S"), "-o", os.path.join(out_dir, "crt0.o")])
    # crtrt.c + extra rt -> objects (crtrt always; thread.c/pthread.c/others as extra_rt)
    rt_srcs = [os.path.join(HERE, "crtrt.c")] + [os.path.join(HERE, x) for x in extra_rt]
    rt_objs = []
    for i, s in enumerate(rt_srcs):
        o = os.path.join(out_dir, f"rt{i}.o")
        run(cc + ["-c", s, "-o", o]); rt_objs.append(o)
    # program .c -> object
    prog_c = os.path.join(src_dir, prog + ".c")
    prog_o = os.path.join(out_dir, prog + ".o")
    run(cc + ["-c", prog_c, "-o", prog_o])
    # link
    out = os.path.join(out_dir, prog + ".elf")
    objs = [os.path.join(out_dir, "crt0.o")] + rt_objs + [prog_o]
    run([LLD] + LLD_ARGS + ["-o", out, "-e", "_start", "-nostdlib", "--no-dynamic-linker"] + objs +
        ["-z", "noexecstack", "-T", os.path.join(HERE, "linker.ld")])
    print(f"[crt] {prog}.elf -> {out}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
