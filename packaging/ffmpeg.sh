#!/usr/bin/env bash
# Build only the codecs used by the audio receiver and its round-trip tests.
set -euo pipefail
work="$PWD/build/media"
mkdir -p "$work"
cd "$work"
curl -fLSs --retry 3 https://ffmpeg.org/releases/ffmpeg-9.1.tar.xz -o ffmpeg-9.1.tar.xz
echo '1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433  ffmpeg-9.1.tar.xz' | sha256sum -c -
tar -xf ffmpeg-9.1.tar.xz
cd ffmpeg-9.1
./configure --prefix="$work/sdk" \
    --arch=x86_64 --target-os=mingw32 --cross-prefix=x86_64-w64-mingw32- \
    --enable-cross-compile --enable-shared --disable-static \
    --disable-debug --disable-doc --disable-programs --disable-network \
    --disable-autodetect --disable-everything \
    --enable-decoder=aac,alac,opus --enable-encoder=aac,alac \
    --enable-filter=aformat,aresample,asetnsamples,anull \
    --extra-ldflags=-static-libgcc
make -j"$(nproc)" V=0 > "$work/compile.log"
make install > "$work/install.log"
cp COPYING.LGPLv2.1 LICENSE.md "$work/sdk/"
cp "$work"/sdk/bin/*.lib "$work/sdk/lib/"
for dll in "$work"/sdk/bin/*.dll; do
    echo "$(basename "$dll")"
    x86_64-w64-mingw32-objdump -p "$dll" | grep 'DLL Name'
done
