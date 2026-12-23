# The caller page and agent, bundled from the pinned moq checkout so captures need no network.
{
  lib,
  stdenvNoCC,
  bun,
  cacert,
  playwright-driver,
  moq,
  moq-libav,
}:
let
  workspace = ''
    export HOME=$TMPDIR
    mkdir workspace
    cp -r --no-preserve=mode ${moq}/{js,patches,package.json,bun.lock} workspace/
    mkdir -p workspace/bench workspace/test/interop/clients
    cp -r --no-preserve=mode ${moq}/bench/browser workspace/bench/
    cp -r --no-preserve=mode ${moq}/test/interop/clients/js-native workspace/test/interop/clients/
    cd workspace
  '';
  # Every platform's optional packages, so one hash covers all hosts. It changes with moq's bun.lock.
  modules = stdenvNoCC.mkDerivation {
    name = "voice-moq-js-modules";
    dontUnpack = true;
    dontFixup = true;
    nativeBuildInputs = [
      bun
      cacert
    ];
    buildPhase = ''
      ${workspace}
      bun install --frozen-lockfile --ignore-scripts --production --linker hoisted --os '*' --cpu '*' \
        --filter @moq/bench-browser --filter @moq/interop-native
    '';
    installPhase = ''
      mkdir $out
      find . -name node_modules -prune -print0 | xargs -0 cp -r --parents -t $out
    '';
    outputHashMode = "recursive";
    outputHashAlgo = "sha256";
    outputHash = "sha256-9BLsH4O54g2/8BHG3HahLnUxkAPnjKZB/GkBp945WEM=";
  };
in
stdenvNoCC.mkDerivation {
  name = "voice-moq-js";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./agent.ts
      ./page.js
      ./caller.mjs
    ];
  };
  dontFixup = true;
  nativeBuildInputs = [ bun ];
  buildPhase = ''
    ${workspace}
    cp -r --no-preserve=mode ${modules}/. .
    ln -s ${moq-libav} js/libav/dist
    # The upstream browser build owns the worklet and workspace resolution, for one page per name.
    cp $src/page.js bench/browser/page/media.ts
    bun bench/browser/build.ts dist voice=$PWD
    cp $src/agent.ts test/interop/clients/js-native/
    bun build test/interop/clients/js-native/agent.ts --target bun --outdir dist/agent
  '';
  installPhase = ''
    mkdir -p $out/node_modules
    cp dist/voice/media.js $out/page.js
    cp -r dist/agent/. $out/
    cp ${moq-libav}/*.wasm* $out/
    cp $src/caller.mjs $out/
    ln -s ${playwright-driver} $out/node_modules/playwright-core
    printf %s ${moq.rev or "unpinned"} > $out/revision
    bun -e 'process.stdout.write(require("./node_modules/@moq/web-transport/package.json").version)' \
      > $out/web-transport.version
  '';
}
