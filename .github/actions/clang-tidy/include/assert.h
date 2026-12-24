//          Copyright Rein Halbersma 2026.
// Distributed under the Boost Software License, Version 1.0.
//    (See accompanying file LICENSE_1_0.txt or copy at
//          http://www.boost.org/LICENSE_1_0.txt)

// For clang-tidy alone: glibc's <assert.h> with the assert macro as its older releases spell it.
// misc-static-assert flags every assert written with the macro of glibc 2.44, a parameter's bounds check included.
// Like <assert.h> itself, this has no include guard.

#include_next <assert.h>

#if defined(__cplusplus) && defined(__GLIBC__) && !defined(NDEBUG)
#undef assert
#define assert(...) (static_cast<bool>(__VA_ARGS__) ? void(0) : __assert_fail(#__VA_ARGS__, __FILE__, __LINE__, __extension__ __PRETTY_FUNCTION__))
#endif
