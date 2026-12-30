#!/usr/bin/env bash
# Build only the codecs used by the audio receiver and its round-trip tests.
set -euo pipefail
work="$PWD/build/media"
mkdir -p "$work"
cd "$work"
case "${1:-x64}" in
    x64)
        arch=x86_64
        flags=(--extra-ldflags=-static-libgcc)
        ;;
    arm64)
        arch=aarch64
        toolchain=llvm-mingw-20261215-ucrt-ubuntu-22.04-x86_64
        curl -fLSs --retry 3 "https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/$toolchain.tar.xz" -o llvm.tar.xz
        echo '7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be  llvm.tar.xz' | sha256sum -c -
        tar -xf llvm.tar.xz
        export PATH="$work/$toolchain/bin:$PATH"
        flags=(--cc=aarch64-w64-mingw32-clang --cxx=aarch64-w64-mingw32-clang++)
        ;;
    *) echo 'Expected x64 or arm64' >&2; exit 2 ;;
esac
prefix="$arch-w64-mingw32-"
curl -fLSs --retry 3 https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz -o ffmpeg-9.1.tar.xz
echo '1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  ffmpeg-9.1.tar.xz' | sha256sum -c -
tar -xf ffmpeg-9.1.tar.xz
cd ffmpeg-9.1
./configure --prefix="$work/sdk" \
    --arch="$arch" --target-os=mingw32 --cross-prefix="$prefix" \
    --enable-cross-compile --enable-shared --disable-static \
    --disable-debug --disable-doc --disable-programs --disable-network \
    --disable-autodetect --disable-everything \
    --enable-decoder=aac,alac,opus --enable-encoder=aac,alac \
    --enable-filter=aformat,aresample,asetnsamples,anull \
    "${flags[@]}" || { tail -80 ffbuild/config.log; exit 1; }
make -j"$(nproc)" V=0 > "$work/compile.log"
make install > "$work/install.log"
cp COPYING.LGPLv2.1 LICENSE.md "$work/sdk/"
cp "$work"/sdk/bin/*.lib "$work/sdk/lib/"
for dll in "$work"/sdk/bin/*.dll; do
    echo "$(basename "$dll")"
    "${prefix}objdump" -p "$dll" | grep 'DLL Name'
done
