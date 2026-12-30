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
    outputHash = "sha256-Uw1kNNBL13jFuhdykIE0z2JxQw2Qiaw3vP6fV7yGung=";
  }
  ''
    export HOME=$TMPDIR
    cp ${./package.json} package.json
    cp ${./bun.lock} bun.lock
    bun install --frozen-lockfile --ignore-scripts
    mkdir -p $out/dist $out/node_modules
    cp node_modules/livekit-client/package.json $out/
    cp node_modules/livekit-client/dist/livekit-client.esm.mjs $out/dist/
    cp node_modules/livekit-client/dist/livekit-client.umd.js $out/dist/
    cp -r node_modules/@bufbuild node_modules/@livekit node_modules/events node_modules/jose node_modules/loglevel node_modules/machina node_modules/sdp-transform node_modules/tslib node_modules/typed-emitter node_modules/webrtc-adapter $out/node_modules/
  ''
