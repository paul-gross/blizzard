#[path = "../fleet-cli-core/codegen/mod.rs"]
mod codegen;
fn main() {
    codegen::generate("runner");
}
