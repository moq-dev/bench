# Both LiveKit adapters load the same prebuilt browser SDK.
{
  runCommand,
  bun,
  cacert,
}:
let
  pin = builtins.substring 0 8 (builtins.hashFile "sha256" ./bun.lock);
in
runCommand "livekit-client-${pin}"
  {
    nativeBuildInputs = [
      bun
      cacert
    ];
    outputHashMode = "recursive";
    outputHash = "sha256-yFY51DBkuh0Xr+V0UuPcdMQVh4mbxNiIK6Z+LyXV3nI=";
  }
  ''
    export HOME=$TMPDIR
    cp ${./package.json} package.json
    cp ${./bun.lock} bun.lock
    bun install --frozen-lockfile --ignore-scripts
    mkdir -p $out/dist
    cp node_modules/livekit-client/package.json $out/
    cp node_modules/livekit-client/dist/livekit-client.umd.js $out/dist/
  ''
