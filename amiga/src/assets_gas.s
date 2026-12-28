/* GAS equivalent of src/assets.s for m68k-amigaos-gcc builds.
 * Uses .section .bsschip so m68k-amigaos-ld tags the Copper list hunk MEMF_CHIP
 * (0x40000000), which vasm -Fhunk's bss_c flag does not preserve across BFD ld. */
	.globl	_hud_font
	.globl	_copper_list_mem
	.globl	_copper_sky_mem

	.section .data
_hud_font:
	.incbin	"build/hud.font"

	.section .bsschip
	.align	4
_copper_list_mem:
	.skip	632
_copper_sky_mem:
	.skip	24
