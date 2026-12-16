#![no_main]
#![no_std]

#[panic_handler]
fn handler(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}

pub unsafe extern "C" fn main() -> ! {
    loop {}
}
