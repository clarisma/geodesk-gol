#!/usr/bin/env bash
# Build a slimmed-down static OpenSSL 3 for linking into gol.
#
# Usage: packaging/build-static-openssl.sh <install-prefix>
#
# Used by the macOS release build (release.yml), so gol does not depend on
# Homebrew's openssl@3 at runtime. (Linux links the system's libssl.so.3.)
#
# release.yml caches <install-prefix>, keyed on a hash of this file:
# changing the version or the options below triggers a rebuild.
set -euo pipefail

PREFIX="${1:?usage: $0 <install-prefix>}"
OPENSSL_VERSION="${OPENSSL_VERSION:-3.5.10}"    # 3.5 = LTS (until 2030)

if [[ -f "$PREFIX/include/openssl/ssl.h" ]]; then
    echo "OpenSSL already present in $PREFIX"
    exit 0
fi

# Static libraries only, nothing but what gol (via cpp-httplib) needs
# as an HTTPS client: TLS 1.2 and 1.3 with the usual modern ciphers.
OPTIONS=(
    # Build only the libraries
    no-shared no-tests no-docs no-apps no-module no-dso no-engine
    no-padlockeng no-afalgeng no-capieng
    # Protocols: keep TLS 1.2/1.3 only
    no-ssl3 no-tls1 no-tls1_1 no-dtls no-quic no-srp no-srtp
    no-ssl-trace no-ktls no-comp
    # PKI/message formats a TLS client doesn't use
    no-cms no-ts no-ct no-ocsp no-http no-cmp no-rfc3779
    # Legacy and regional algorithms
    no-legacy no-idea no-seed no-camellia no-aria no-sm2 no-sm3 no-sm4
    no-whirlpool no-mdc2 no-rc2 no-rc4 no-rc5 no-bf no-cast no-md4
    no-rmd160 no-des no-gost no-siphash no-scrypt no-argon2 no-dsa no-ec2m
    # Post-quantum signatures (no certificates use them yet). ML-KEM stays:
    # OpenSSL 3.5 uses it in its default TLS 1.3 key exchange.
    no-slh-dsa no-ml-dsa
    # Misc
    no-async no-ui-console
)

# OpenSSL's Configure needs a few Perl modules that the manylinux
# (AlmaLinux) images don't ship by default
if [[ "$(uname -s)" == Linux ]] && ! perl -MIPC::Cmd -MTime::Piece -e1 2>/dev/null; then
    if command -v dnf >/dev/null; then dnf install -y perl-IPC-Cmd perl-Time-Piece
    elif command -v yum >/dev/null; then yum install -y perl-IPC-Cmd perl-Time-Piece
    fi
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

curl -fsSL -o openssl.tar.gz \
    "https://github.com/openssl/openssl/releases/download/openssl-${OPENSSL_VERSION}/openssl-${OPENSSL_VERSION}.tar.gz"
tar xzf openssl.tar.gz
cd "openssl-${OPENSSL_VERSION}"

EXTRA=()
case "$(uname -s)" in
    Darwin)
        export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-11.0}"
        case "${ARCHFLAGS:-$(uname -m)}" in
            *x86_64*) TARGET=darwin64-x86_64-cc ;;
            *)        TARGET=darwin64-arm64-cc ;;
        esac
        EXTRA+=("-mmacosx-version-min=${MACOSX_DEPLOYMENT_TARGET}")
        ;;
    Linux)
        case "$(uname -m)" in
            aarch64) TARGET=linux-aarch64 ;;
            *)       TARGET=linux-x86_64 ;;
        esac
        ;;
    *)
        echo "Unsupported OS: $(uname -s)" >&2
        exit 1
        ;;
esac

# --libdir=lib keeps the layout predictable for FindOpenSSL (otherwise
# lib64 on some Linux targets). Certificates: on macOS, cpp-httplib loads
# them from the Keychain, so OPENSSLDIR doesn't need to exist on the
# user's machine.
./Configure "$TARGET" --prefix="$PREFIX" --libdir=lib \
    "${OPTIONS[@]}" "${EXTRA[@]}"

JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || sysctl -n hw.ncpu)"
make -j"$JOBS" build_libs
make install_dev

echo "Static OpenSSL ${OPENSSL_VERSION} installed in $PREFIX:"
ls -l "$PREFIX/lib/"*.a
