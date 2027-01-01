//! Workspace dependencies, including dev edges, must stay below their callers.
#[test]
fn dependencies() {
    let output = std::process::Command::new(env!("CARGO"))
        .args(["metadata", "--no-deps", "--format-version=1", "--locked"])
        .output()
        .unwrap();
    assert!(output.status.success());
    let metadata: serde_json::Value = serde_json::from_slice(&output.stdout).unwrap();
    let rank = |name: &str| match name {
        "yf-domain" => 0,
        "yf-context" | "yf-provider" | "yf-book" | "yf-store" => 1,
        "yf-translate" | "yf-qa" => 2,
        "yf-app" => 3,
        "yf-api" => 4,
        "yf-cli" => 5,
        _ => panic!("unknown layer: {name}"),
    };
    for package in metadata["packages"].as_array().unwrap() {
        let name = package["name"].as_str().unwrap();
        let layer = rank(name);
        for dep in package["dependencies"].as_array().unwrap() {
            let target = dep["name"].as_str().unwrap();
            assert!(!target.starts_with("pyo3"), "{name} links to Python");
            if target.starts_with("yf-") {
                assert!(rank(target) < layer, "{name} -> {target}");
            }
        }
    }
}
