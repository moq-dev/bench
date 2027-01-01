# Fixed-output JS dependencies for the offline adapter build scripts.
{
  stdenvNoCC,
  bun,
  cacert,
  moq,
}:
let
  # The moq lockfile that outputHash was computed from. Update both together.
  lockHash = "8d726309cc500839f693c5cff8042e0f2840fda8cab417cea7f56aa7b894249d";
in
stdenvNoCC.mkDerivation {
  name = "voice-moq-js-modules-${builtins.substring 0 8 lockHash}";
  passthru.lockMatches = builtins.hashFile "sha256" "${moq}/bun.lock" == lockHash;
  dontUnpack = true;
  dontFixup = true;
  nativeBuildInputs = [
    bun
    cacert
  ];
  buildPhase = ''
    export HOME=$TMPDIR
    mkdir workspace
    cp -r --no-preserve=mode ${moq}/{js,patches,package.json,bun.lock} workspace/
    mkdir -p workspace/bench workspace/test/interop/clients
    cp -r --no-preserve=mode ${moq}/bench/browser workspace/bench/
    cp -r --no-preserve=mode ${moq}/test/interop/clients/js-native workspace/test/interop/clients/
    cd workspace
    bun install --frozen-lockfile --ignore-scripts --production --linker hoisted --os '*' --cpu '*' \
      --filter @moq/bench-browser --filter @moq/interop-native
  '';
  installPhase = ''
    mkdir $out
    find . -name node_modules -prune -print0 | xargs -0 cp -r --parents -t $out
  '';
  outputHashMode = "recursive";
  outputHashAlgo = "sha256";
  outputHash = "sha256-ppKgO8bTa3F3jaiqBZ40XDpBeKsCkirBpabvX4gjBnU=";
}
