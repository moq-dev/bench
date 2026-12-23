# The media page, driver and relay from one pinned moq checkout, so captures need no network.
{
  lib,
  stdenvNoCC,
  bun,
  playwright-driver,
  moq,
  moq-libav,
  moq-relay,
  workspace,
  modules,
}:
stdenvNoCC.mkDerivation {
  name = "moq-js-relay";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./page.js
      ./driver.mjs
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
    bun bench/browser/build.ts dist relay=$PWD
  '';
  installPhase = ''
    mkdir -p $out/node_modules
    cp dist/relay/media.js $out/page.js
    cp $src/driver.mjs $out/
    ln -s ${moq-relay}/bin/moq-relay $out/moq-relay
    ln -s ${playwright-driver} $out/node_modules/playwright-core
    printf %s ${moq.rev or "unpinned"} > $out/revision
  '';
}
