/* Minimal Cortex-M55 startup and ARM semihosting glue for QEMU mps3-an547 tests.
 * Test-only emulation harness; not STM32N657 startup or board firmware.
 */

#include <stdint.h>

extern uint32_t _estack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;

int main(void);

#define SCB_CPACR (*(volatile uint32_t *)0xE000ED88u)
#define SEMIHOST_SYS_WRITE0 0x04u
#define SEMIHOST_SYS_EXIT_EXTENDED 0x20u
#define ADP_STOPPED_APPLICATION_EXIT 0x20026u

static inline void semihost_call(uint32_t op, const void *arg) {
    register uint32_t r0 __asm__("r0") = op;
    register const void *r1 __asm__("r1") = arg;
    __asm__ volatile("bkpt #0xAB" : "+r"(r0) : "r"(r1) : "memory");
}

void qemu_puts(const char *text) {
    semihost_call(SEMIHOST_SYS_WRITE0, text);
}

__attribute__((noreturn)) void qemu_exit(int status) {
    uint32_t params[2] = {ADP_STOPPED_APPLICATION_EXIT, (uint32_t)status};
    semihost_call(SEMIHOST_SYS_EXIT_EXTENDED, params);
    for (;;) {
        __asm__ volatile("wfi");
    }
}

void Reset_Handler(void);
void HardFault_Handler(void);
void Default_Handler(void);

typedef struct {
    void *initial_sp;
    void (*handlers[15])(void);
} m55_vector_table;

__attribute__((section(".isr_vector"), used))
const m55_vector_table g_vector_table = {
    &_estack,
    {
        Reset_Handler,
        Default_Handler,    /* NMI */
        HardFault_Handler,  /* HardFault */
        Default_Handler,    /* MemManage */
        Default_Handler,    /* BusFault */
        Default_Handler,    /* UsageFault */
        Default_Handler,    /* SecureFault */
        0,
        0,
        0,
        Default_Handler,    /* SVCall */
        Default_Handler,    /* DebugMonitor */
        0,
        Default_Handler,    /* PendSV */
        Default_Handler,    /* SysTick */
    },
};

void Reset_Handler(void) {
    /* Enable CP10 and CP11 full access (FPU + MVE) before running hard-float code. */
    SCB_CPACR |= (0xFu << 20);
    __asm__ volatile("dsb" ::: "memory");
    __asm__ volatile("isb" ::: "memory");

    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;
    while (dst < &_edata) {
        *dst++ = *src++;
    }
    dst = &_sbss;
    while (dst < &_ebss) {
        *dst++ = 0u;
    }

    int code = main();
    qemu_exit(code);
}

void HardFault_Handler(void) {
    qemu_puts("[QEMU-M55] HARDFAULT\n");
    qemu_exit(2);
}

void Default_Handler(void) {
    qemu_puts("[QEMU-M55] UNEXPECTED_EXCEPTION\n");
    qemu_exit(3);
}
