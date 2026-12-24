# The media page, bundled from the pinned moq checkout so captures need no network.
{
  stdenvNoCC,
  bun,
  playwright-driver,
  moq,
  moq-libav,
  workspace,
  modules,
}:
stdenvNoCC.mkDerivation {
  name = "moq-js-relay";
  src = ./page.js;
  dontUnpack = true;
  dontFixup = true;
  nativeBuildInputs = [ bun ];
  buildPhase = ''
    ${workspace}
    cp -r --no-preserve=mode ${modules}/. .
    ln -s ${moq-libav} js/libav/dist
    # The upstream browser build owns the worklet and workspace resolution, for one page per name.
    cp $src bench/browser/page/media.ts
    bun bench/browser/build.ts dist relay=$PWD
  '';
  installPhase = ''
    mkdir -p $out/node_modules
    cp dist/relay/media.js $out/page.js
    ln -s ${playwright-driver} $out/node_modules/playwright-core
    printf %s ${moq.rev or "unpinned"} > $out/revision
  '';
}
