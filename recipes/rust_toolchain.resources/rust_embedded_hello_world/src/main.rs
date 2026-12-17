// Copyright 2025 The Fuchsia Authors. All rights reserved.
// Use of this source code is governed by a BSD-style license that can be
// found in the LICENSE file.

#![no_main]
#![no_std]

#[panic_handler]
fn handler(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}

pub unsafe extern "C" fn main() -> ! {
    loop {}
}
