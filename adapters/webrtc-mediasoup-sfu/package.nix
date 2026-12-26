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
    # Include every optional esbuild binary so the hash is independent of the host platform.
    outputHash = "sha256-6i80qJeAxzR06vqr23OgyRHnncnSv5ATjtLoj0EyTrI=";
  }
  ''
    export HOME=$TMPDIR
    cp ${./package.json} package.json
    cp ${./package-lock.json} package-lock.json
    npm ci --ignore-scripts --no-audit --no-fund --os '*' --cpu '*'
    mkdir $out
    mv node_modules $out/
  ''
