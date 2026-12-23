/* user_main_argv.c —— 面向"需要 POSIX argv"的程序的入口桥接。
 *
 * ## 它现在做什么（2026-12-20 收敛）
 *
 * **只做两件机械事**：注册环境、跑 C++ 静态构造；然后把 POSIX argv 的构造
 * 交给**唯一实现** `__boruix_posix_argv`（libsys 的 `argv` 模块，C 与 Rust 共用）。
 *
 * ## 为什么把合成逻辑搬走
 *
 * 此前本文件自己读 AT_EXECFN + 拆词，而 Rust 侧**根本没有**这套语义——同一个程序
 * 用 C 写得到 `argc=1 + argv[0]=程序名`，用 Rust 写得到 `argc=0`。两套语义对
 * `std::env::args()` 是致命的（std 移植第一天就踩）。故规则收进 libsys 一处，
 * 本文件退化成 C ABI 适配器。
 *
 * ## 已知边界（S39）
 *
 * - 不处理引号与转义：本系统命令行引号语义尚未定义。定义后改的是
 *   `libsys/src/cmdline.rs` 的 `split_words`（单点），本文件不用动。
 * - 词数上限由本文件的 av[] 与 line[] 容量决定；装不下时 `__boruix_posix_argv`
 *   返回 -1，本文件**如实报错退出**，绝不静默截断（S09）。
 */

#include "boruix_crt.h"

extern int main(int argc, char **argv);
extern void __boruix_init_environ(long argc, const char *const *argv);

/* libsys 的单点实现（C ABI）。返回 argv 条数；缓冲不足返回 -1。
 * 形参类型对照：Rust `isize` -> long，`usize` -> unsigned long（x86_64 LP64）。 */
extern long __boruix_posix_argv(long argc, const char *const *argv,
                                 char **out, unsigned long out_cap,
                                 char *buf, unsigned long buf_cap);

extern long write(int fd, const void *buf, unsigned long n);
/* **main 返回就必须退出**（POSIX 语义）：`_start` 末尾是 `ud2`，若 user_main 只是
 * `return rc`，控制流回到 _start 就变成非法指令（实测 `sig=4 vector=6`）。 */
extern void exit(int code);

/* argv 条数上限（含 argv[0]）。与 libsys ARGV_MAX 同值：那边是唯一的语义上限，
 * 这边只是**缓冲区容量**。两者不一致时以小的为准（多给的槽位用不上）。 */
#define BX_MAX_ARGS 64
/* 命令行字符串区容量：与 libsys MAX_CMDLINE_BYTES 同值（4096）。 */
#define BX_LINE_MAX 4096

int user_main(long argc, const char *const *argv) {
    static char line[BX_LINE_MAX];
    static char *av[BX_MAX_ARGS + 1]; /* +1 = NULL 终结槽 */
    long n;

    /* 环境注册与 user_main.c 同一单点（getenv/environ 才可用）。 */
    __boruix_init_environ(argc, argv);
    /* C++ 静态构造：与 user_main.c **同一单点**（csrc/boruix_crt.h）。 */
    __boruix_run_ctors();

    n = __boruix_posix_argv(argc, argv, av, (unsigned long)(BX_MAX_ARGS + 1),
                            line, (unsigned long)sizeof(line));
    if (n < 0) {
        /* 如实失败：参数装不下时**不跑** main——跑一个被截断的 argv 会让程序
         * 以为参数生效了而实际没有（S09：错误优于伪造）。 */
        static const char msg[] =
            "user_main: argv too long for entry buffers; refusing to run with truncated argv\n";
        (void)write(2, msg, sizeof(msg) - 1);
        return 1;
    }

    {
        int rc = main((int)n, av);
        __boruix_run_dtors();
        // **不返回**：`_start` 末尾是 `ud2`，返回即非法指令。跑完析构就退出。
        exit(rc);
        return rc; // 不可达（exit 不返回），保留以满足函数返回类型
    }
}
