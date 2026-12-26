# Only dependencies enter the shell. The runner bundles the current peer.js offline.
{
  runCommand,
  stdenvNoCC,
  nodejs_24,
  cacert,
}:
let
  pin = builtins.substring 0 8 (builtins.hashFile "sha256" ./package-lock.json);
in
runCommand "mediasoup-sfu-${pin}"
  {
    nativeBuildInputs = [
      nodejs_24
      cacert
    ];
    outputHashMode = "recursive";
    # npm installs the host's optional esbuild binary.
    outputHash =
      {
        aarch64-linux = "sha256-kWTJZCf8e9tvv/CT1bQzuRhEz6oorsi04i5XKoKzXzw=";
        x86_64-linux = "sha256-cS6ZHHxrZzhHtGECsJSb+g0hWcAaZtFMKxqxQIq+1H0=";
        aarch64-darwin = "sha256-/EKZio5RKI7UQ69aFRYafaw1txl24T+Nj3Ljyew1sgk=";
      }
      .${stdenvNoCC.hostPlatform.system};
  }
  ''
    export HOME=$TMPDIR
    cp ${./package.json} package.json
    cp ${./package-lock.json} package-lock.json
    npm ci --ignore-scripts --no-audit --no-fund
    mkdir $out
    mv node_modules $out/
  ''
