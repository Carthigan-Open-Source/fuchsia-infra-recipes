# An arm64 QEMU BIOS

`qemu_fw.bios` is a firmware blob that can act as an arm64 QEMU "BIOS" under
pure emulation. It was created with only two properties in mind:

* Beyond feature-parity with QEMU's built-in PSCI logic, it leaves behind
  EL3-resident firmware implementing the standard [ARM TRNG (True Random
  Number Generation) SMCCC interface][trng]. This enables us to exercise TRNG
  support in the kernel and opens up avenues for testing Fuchsia under pKVM
  booted via `pvmfw` (Android's pVM "firmware") in emulated contexts, which
  relies on a TRNG being present.

* It can automatically chain into booting images passed under `-kernel` and
  `-initrd` to QEMU, sourcing them from QEMU's `fw_cfg` device. This allows us
  optionally pass the firmware to QEMU under `-bios` without needing to change
  any other aspect of how our QEMU runners boot.

Beyond these two properties, the implementation is actually immaterial to the
project. Although it is worth noting here that it was created out of the
[ARM Trusted Firmware-A][tf-a] reference project, using the "QEMU" platform and
embedding [u-boot][u-boot] as a BL33.

## Virt machine requirements

The implementation makes the following two assumptions about the QEMU virt
machine configuration in which it is run:

* It uses a GICv3 for its interrupt controller;

* FEAT_RNG must be enabled, which is optional from ARM v8.4 onward.

[trng]: https://developer.arm.com/documentation/100685/0000/Overview-of-Arm-True-Random-Number-Generator--TRNG-
[tf-a]: https://github.com/ARM-software/arm-trusted-firmware
[u-boot]: https://github.com/u-boot/u-boot
