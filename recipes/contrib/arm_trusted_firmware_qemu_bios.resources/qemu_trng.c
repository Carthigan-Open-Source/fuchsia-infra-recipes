// Copyright 2026 The Fuchsia Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#include <stdint.h>

#include <arch/aarch64/arch_features.h>
#include <common/debug.h>
#include <lib/smccc.h>
#include <plat/common/plat_trng.h>
#include <tools_share/uuid.h>

// A platform implementation of a TRNG requires definitions for each of
// plat_trng_uuid, plat_get_entropy(), and plat_entropy_setup(). This gives a
// simple one suitable for QEMU leveraging the RNDR instruction when present.

DEFINE_SVC_UUID2(_plat_trng_uuid,
	0x23523c58, 0x7448, 0x4083, 0x9d, 0x16,
	0xe3, 0xfa, 0xb9, 0xf1, 0x73, 0xbc
);
uuid_t plat_trng_uuid;

void plat_entropy_setup(void)
{
	plat_trng_uuid = _plat_trng_uuid;

    if (!is_feat_rng_supported()) {
		ERROR("FEAT_RNG not supported\n");
		panic();
	}

	// Initialize the entropy source and trigger RNG generation
    uint64_t entropy;
	if (!plat_get_entropy(&entropy)) {
		ERROR("Failed to setup entropy\n");
		panic();
	}
}

bool plat_get_entropy(uint64_t *out)
{
	*out = read_rndr();
	return true;
}
