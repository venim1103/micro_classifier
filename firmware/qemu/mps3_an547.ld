/* Linker script for QEMU mps3-an547 (Corstone-300 Cortex-M55) test execution only.
 * Not an STM32N657 memory map or deployment linker configuration.
 */

MEMORY
{
    ITCM (rx)  : ORIGIN = 0x00000000, LENGTH = 512K
    DTCM (rwx) : ORIGIN = 0x20000000, LENGTH = 512K
}

_estack = ORIGIN(DTCM) + LENGTH(DTCM);

ENTRY(Reset_Handler)

SECTIONS
{
    .text :
    {
        KEEP(*(.isr_vector))
        *(.text*)
        *(.rodata*)
        . = ALIGN(8);
    } > ITCM

    .ARM.extab :
    {
        *(.ARM.extab* .gnu.linkonce.armextab.*)
    } > ITCM

    .ARM.exidx :
    {
        __exidx_start = .;
        *(.ARM.exidx* .gnu.linkonce.armexidx.*)
        __exidx_end = .;
    } > ITCM

    _sidata = LOADADDR(.data);

    .data : ALIGN(8)
    {
        _sdata = .;
        *(.data*)
        . = ALIGN(8);
        _edata = .;
    } > DTCM AT > ITCM

    .bss (NOLOAD) : ALIGN(8)
    {
        _sbss = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(8);
        _ebss = .;
    } > DTCM

    /DISCARD/ :
    {
        *(.comment)
        *(.note*)
    }
}
