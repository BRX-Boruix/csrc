/* crt_start.S —— 动态程序（PIE）的进程入口。
 *
 * 为什么需要它：链接共享 libc 时，`libc.a` 不再被链进程序，而里面的 `_start` 是 **weak**，
 * 归档索引不保证收录它 ⇒ `-e _start` 找不到定义 ⇒ `e_entry = 0`（实测），程序无法执行。
 * 这里给程序**自己**一份 `_start`（PIC，随程序重定位）。
 *
 * 它与 libsys 的 `_start` 语义一致：argc = [rsp]，argv = rsp+8，然后调 `user_main`。
 * `user_main` 现在以 `exit(rc)` 收尾，故 `ud2` 不可达。
 */
    .text
    .globl _start
    .type _start,@function
_start:
    xorq %rbp, %rbp
    movq (%rsp), %rdi
    leaq 8(%rsp), %rsi
    andq $-16, %rsp
    call user_main
    ud2
    .size _start, .-_start
