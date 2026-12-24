/* What GCC and vbcc write differently. */
#ifndef COMPILER_H
#define COMPILER_H

/* A parameter that the assembly takes in a register: REG("d0", uint16_t count).
 * GCC wants the register after the parameter, vbcc before it. */
#ifdef __VBCC__
#define REG(reg, param) __reg(reg) param
#else
#define REG(reg, param) param __asm(reg)
#endif

/* Keeps the memory accesses before it in front of those after it. GCC may otherwise move
 * the accesses to ordinary variables past one to a hardware register, such as the write
 * that turns an interrupt off. */
#ifdef __VBCC__
#define COMPILER_BARRIER()
#else
#define COMPILER_BARRIER() __asm volatile("" : : : "memory")
#endif

#endif
