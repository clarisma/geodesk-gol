cmake_minimum_required(VERSION 3.15)

project(geodesk-gol)

include(GNUInstallDirs)

option(GOL_DIAGNOSTICS "Enable diagnostic commands" OFF)
option(GOL_EXPERIMENTAL "Enable experimental features" OFF)
option(GOL_UPDATE_STATISTICS "Enable reporting of update statistics" OFF)
option(GOL_STATIC_OPENSSL "Link OpenSSL statically (non-Windows)" OFF)

# Set C++ standard
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Ensure MSVC runtime selection is honored
cmake_policy(SET CMP0091 NEW)

# MSVC: use static runtime in all configs
#   Debug    -> /MTd   (MultiThreadedDebug)
#   *others* -> /MT    (MultiThreaded)
if (MSVC)
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang|GNU")
    # set(SANITIZE_FLAGS -fsanitize=address -fno-omit-frame-pointer)
elseif(MSVC)
    set(SANITIZE_FLAGS /fsanitize=address /GS /RTC1 /analyze)
endif()

# Apply only to Debug and RelWithDebInfo builds
# if(CMAKE_BUILD_TYPE MATCHES "Debug|RelWithDebInfo")
if(CMAKE_BUILD_TYPE MATCHES "Debug")
    message(STATUS "Enabled debugging options: ${SANITIZE_FLAGS}")
    add_compile_options(${SANITIZE_FLAGS})
    add_link_options(${SANITIZE_FLAGS})
endif()

if (MSVC)
    add_compile_options(/Zc:__cplusplus)
    if (CMAKE_BUILD_TYPE MATCHES "Release|RelWithDebInfo")
        set(CMAKE_INTERPROCEDURAL_OPTIMIZATION TRUE)
    endif()
else()
    if (CMAKE_BUILD_TYPE MATCHES "Release|RelWithDebInfo")
        message(STATUS "Applying optimization flags for size reduction")
        add_compile_options(-ffunction-sections -fdata-sections)
        if(APPLE)
            add_link_options(-Wl,-dead_strip)
        else() # Linux, BSD with GNU ld/lld
            add_link_options(-Wl,--gc-sections)
            add_link_options(-s)
        endif()
    endif()
    if (CMAKE_BUILD_TYPE MATCHES "Release")
        message(STATUS "Stripping symbols for size reduction")

    endif()
endif()

# Set the CMAKE_CXX_FLAGS_RELWITHDEBINFO variable to remove the NDEBUG definition
# This approach ensures that assertions are enabled in RelWithDebInfo configuration
set(CMAKE_CXX_FLAGS_RELWITHDEBINFO "${CMAKE_CXX_FLAGS_RELWITHDEBINFO} -U NDEBUG")

set(BUILD_SHARED_LIBS OFF)

# Try to get version from CI override, otherwise from git tag.
set(GEODESK_GOL_VERSION "" CACHE STRING "GOL Version (Major.Minor.Patch)")
if(NOT GEODESK_GOL_VERSION)
    # Use git describe only once per configure
    execute_process(
            COMMAND git describe --tags --match "v[0-9]*" --abbrev=0
            WORKING_DIRECTORY "${CMAKE_SOURCE_DIR}"
            OUTPUT_VARIABLE GIT_TAG
            OUTPUT_STRIP_TRAILING_WHITESPACE
            ERROR_QUIET
    )
    # Accept vX.Y.Z, vX.Y.Z-rc.N, etc. Extract just X.Y.Z.
    if(GIT_TAG MATCHES "^v?([0-9]+)\\.([0-9]+)\\.([0-9]+)")
        set(GEODESK_GOL_VERSION
            "${CMAKE_MATCH_1}.${CMAKE_MATCH_2}.${CMAKE_MATCH_3}")
    else()
        set(GEODESK_GOL_VERSION "0.0.0")
    endif()
endif()
add_compile_definitions(GEODESK_GOL_VERSION="${GEODESK_GOL_VERSION}")
message("GOL: Version ${GEODESK_GOL_VERSION}")

include(FetchContent)

FetchContent_Declare(zlib
    URL https://github.com/madler/zlib/archive/refs/tags/v1.3.1.tar.gz
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
FetchContent_MakeAvailable(zlib)

# For non-Windows platforms, we use cpp-httplib
if (NOT WIN32)
    message(STATUS "Configuring cpp-httplib with OpenSSL support")
    FetchContent_Declare(
            cpphttplib
            GIT_REPOSITORY https://github.com/yhirose/cpp-httplib.git
            GIT_TAG  v0.47.0   # uses OpenSSl 3.0
    )
    FetchContent_MakeAvailable(cpphttplib)
    # Find OpenSSL and enable its usage for cpp-httplib
    if(GOL_STATIC_OPENSSL)
        set(OPENSSL_USE_STATIC_LIBS TRUE)
    endif()
    find_package(OpenSSL 3.0 REQUIRED)
    add_compile_definitions(CPPHTTPLIB_OPENSSL_SUPPORT)
    message(STATUS "cpphttplib_SOURCE_DIR = ${cpphttplib_SOURCE_DIR}")
endif()

# Include the libgeodesk subdirectory
if(GEODESK_SOURCE_DIR)
    message("GOL: Including GeoDesk locally from ${GEODESK_SOURCE_DIR}")
    add_subdirectory(${GEODESK_SOURCE_DIR} ${CMAKE_BINARY_DIR}/_libgeodesk)
else()
    include(FetchContent)
    FetchContent_Declare(geodesk GIT_REPOSITORY
            https://github.com/clarisma/libgeodesk.git
            GIT_TAG main)
    FetchContent_MakeAvailable(geodesk)
endif()

file(GLOB_RECURSE SOURCE_FILES "src/*.cpp")

# Create the executable target
add_executable(gol ${SOURCE_FILES})
target_compile_definitions(gol PRIVATE GOL_BUILD_STATS)
message("GOL_DIAGNOSTICS: ${GOL_DIAGNOSTICS}")
if(GOL_DIAGNOSTICS)
    message("GOL: Building with diagnostic commands")
    target_compile_definitions(gol PRIVATE GOL_DIAGNOSTICS)
endif()
if(GOL_EXPERIMENTAL)
    message("GOL: Building with experimental features")
    target_compile_definitions(gol PRIVATE GOL_EXPERIMENTAL)
endif()
if(GOL_UPDATE_STATISTICS)
    message("GOL: Building with update statistics")
    target_compile_definitions(gol PRIVATE GOL_UPDATE_STATISTICS)
endif()

# Enable zlib wrapper classes
target_compile_definitions(gol PRIVATE CLARISMA_WITH_ZLIB)
# Include directories for geodesk-gol
target_include_directories(gol PRIVATE include src lib/libgeodesk/include
    ${zlib_SOURCE_DIR} ${cpphttplib_SOURCE_DIR})

if (CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    message("GOL: Disabled warnings about non-standard class layout")
    # (add_compile_options() here would be too late, gol already exists)
    target_compile_options(gol PRIVATE -Wno-invalid-offsetof)
endif()

if (MINGW AND CMAKE_BUILD_TYPE MATCHES "Release|RelWithDebInfo")
    # Make the whole runtime static
    target_link_options(gol  PRIVATE -static -static-libgcc -static-libstdc++)
endif()

# Link geodesk-gol with libgeodesk
target_link_libraries(gol PRIVATE geodesk zlibstatic gtl)
# Link the libraries for SSL support: WinHTTP or OpenSSL
if (WIN32)
    target_link_libraries(gol PRIVATE winhttp)
else()
    # target_link_libraries(gol PRIVATE cpphttplib)
    target_link_libraries(gol PRIVATE OpenSSL::SSL OpenSSL::Crypto)
endif()

# Required for cpp-httblib’s automatic Keychain certificate support on macOS
if(APPLE)
    target_link_libraries(gol PRIVATE
            "-framework CoreFoundation"
            "-framework Security"
    )
endif()

if(GEODESK_SOURCE_DIR)
    if (CMAKE_SYSTEM_NAME STREQUAL "Windows")
        set(INSTALL_TARGET "D:/geodesk/tests/gol.exe")
    else()
        set(INSTALL_TARGET "/home/md/geodesk/tests/gol")
    endif()

    add_custom_command(TARGET gol POST_BUILD
            COMMAND ${CMAKE_COMMAND} -E copy
            $<TARGET_FILE:gol>
            ${INSTALL_TARGET}
    )
else()
    install(TARGETS gol RUNTIME DESTINATION "${CMAKE_INSTALL_BINDIR}")
endif()


