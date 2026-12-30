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
        aarch64-linux = "sha256-yHE9o2a5nrB31QqufS3S184z2XTMzypI5ZTmP8D9lcY=";
        x86_64-linux = "sha256-E2Yk6JLDp+0rchTW6zIZAYN2QJUUB+R1oqims+2LdW0=";
        aarch64-darwin = "sha256-sSZeuqHwfa3NoxGOxfRQXFd6o+0QovnOn46n50KWXW4=";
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
