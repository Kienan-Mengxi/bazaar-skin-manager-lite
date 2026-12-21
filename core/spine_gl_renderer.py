#!/usr/bin/env python3
"""Zero-dependency Windows OpenGL offscreen FBO renderer for live Spine previews."""

from __future__ import annotations

import array
import ctypes
from ctypes import wintypes
from pathlib import Path

from PIL import Image

from spine_runtime import EvaluatedFrame, SpineSkeletonRuntime

# OpenGL constants
GL_COLOR_BUFFER_BIT = 0x00004000
GL_STENCIL_BUFFER_BIT = 0x00000400
GL_TRIANGLES = 0x0004
GL_TRIANGLE_FAN = 0x0006
GL_QUADS = 0x0007
GL_UNSIGNED_BYTE = 0x1401
GL_UNSIGNED_INT = 0x1405
GL_FLOAT = 0x1406
GL_TEXTURE_2D = 0x0DE1
GL_RGBA = 0x1908
GL_RGBA8 = 0x8058
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_LINEAR = 0x2601
GL_CLAMP_TO_EDGE = 0x812F
GL_BLEND = 0x0BE2
GL_STENCIL_TEST = 0x0B90
GL_ZERO = 0
GL_ONE = 1
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_DST_COLOR = 0x0306
GL_ONE_MINUS_SRC_COLOR = 0x0301
GL_ALWAYS = 0x0207
GL_EQUAL = 0x0202
GL_KEEP = 0x1E00
GL_REPLACE = 0x1E01
GL_PROJECTION = 0x1701
GL_MODELVIEW = 0x1700
GL_VERTEX_ARRAY = 0x8074
GL_TEXTURE_COORD_ARRAY = 0x8078
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_PACK_ALIGNMENT = 0x0D05

# Framebuffer constants
GL_FRAMEBUFFER = 0x8D40
GL_RENDERBUFFER = 0x8D41
GL_COLOR_ATTACHMENT0 = 0x8CE0
GL_DEPTH_STENCIL_ATTACHMENT = 0x821A
GL_DEPTH24_STENCIL8 = 0x88F0
GL_FRAMEBUFFER_COMPLETE = 0x8CD5


class _PIXELFORMATDESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("nSize", wintypes.WORD),
        ("nVersion", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("iPixelType", ctypes.c_ubyte),
        ("cColorBits", ctypes.c_ubyte),
        ("cRedBits", ctypes.c_ubyte),
        ("cRedShift", ctypes.c_ubyte),
        ("cGreenBits", ctypes.c_ubyte),
        ("cGreenShift", ctypes.c_ubyte),
        ("cBlueBits", ctypes.c_ubyte),
        ("cBlueShift", ctypes.c_ubyte),
        ("cAlphaBits", ctypes.c_ubyte),
        ("cAlphaShift", ctypes.c_ubyte),
        ("cAccumBits", ctypes.c_ubyte),
        ("cAccumRedBits", ctypes.c_ubyte),
        ("cAccumGreenBits", ctypes.c_ubyte),
        ("cAccumBlueBits", ctypes.c_ubyte),
        ("cAccumAlphaBits", ctypes.c_ubyte),
        ("cDepthBits", ctypes.c_ubyte),
        ("cStencilBits", ctypes.c_ubyte),
        ("cAuxBuffers", ctypes.c_ubyte),
        ("iLayerType", ctypes.c_ubyte),
        ("bReserved", ctypes.c_ubyte),
        ("dwLayerMask", wintypes.DWORD),
        ("dwVisibleMask", wintypes.DWORD),
        ("dwDamageMask", wintypes.DWORD),
    ]


class SpineGLRenderer:
    """Hardware-accelerated OpenGL FBO renderer for SpineSkeletonRuntime on Windows."""

    def __init__(
        self,
        runtime: SpineSkeletonRuntime,
        background_image: Image.Image | None = None,
        preloaded_pages: list[Image.Image] | None = None,
    ) -> None:
        self.runtime = runtime
        self._closed = False
        self._hwnd = None
        self._hdc = None
        self._hrc = None
        self._fbo = 0
        self._color_tex = 0
        self._rbo = 0
        self._fbo_w = 0
        self._fbo_h = 0
        self._page_textures: list[int] = []
        self._bg_texture: int = 0
        self._custom_bg_texture: int = 0
        self._read_buf = None

        # Use dedicated WinDLL handles so argtypes/restype mutations never collide
        # with global ctypes.windll singletons used by Tkinter or other modules.
        self._user32 = ctypes.WinDLL("user32")
        self._gdi32 = ctypes.WinDLL("gdi32")
        self._gl = ctypes.WinDLL("opengl32")

        try:
            self._bind_win32_gl()
            self._init_context()
            self._init_fbo_procs()
            self._upload_pages(preloaded_pages)
            if background_image is not None:
                self._bg_texture = self._upload_pil_image(background_image.convert("RGBA"))
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise

    def _bind_win32_gl(self) -> None:
        u = self._user32
        g = self._gdi32
        gl = self._gl

        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.DestroyWindow.argtypes = [wintypes.HWND]

        g.ChoosePixelFormat.argtypes = [wintypes.HDC, ctypes.POINTER(_PIXELFORMATDESCRIPTOR)]
        g.SetPixelFormat.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.POINTER(_PIXELFORMATDESCRIPTOR)]

        gl.wglCreateContext.argtypes = [wintypes.HDC]
        gl.wglCreateContext.restype = wintypes.HANDLE
        gl.wglMakeCurrent.argtypes = [wintypes.HDC, wintypes.HANDLE]
        gl.wglDeleteContext.argtypes = [wintypes.HANDLE]
        gl.wglGetProcAddress.argtypes = [ctypes.c_char_p]
        gl.wglGetProcAddress.restype = ctypes.c_void_p

        gl.glViewport.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        gl.glMatrixMode.argtypes = [ctypes.c_uint]
        gl.glLoadIdentity.argtypes = []
        gl.glOrtho.argtypes = [
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_double,
        ]
        gl.glClearColor.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
        gl.glClearStencil.argtypes = [ctypes.c_int]
        gl.glClear.argtypes = [ctypes.c_uint]
        gl.glEnable.argtypes = [ctypes.c_uint]
        gl.glDisable.argtypes = [ctypes.c_uint]
        gl.glBlendFunc.argtypes = [ctypes.c_uint, ctypes.c_uint]
        gl.glColor4f.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
        gl.glColorMask.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
        gl.glStencilFunc.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
        gl.glStencilOp.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
        gl.glStencilMask.argtypes = [ctypes.c_uint]
        gl.glGenTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        gl.glDeleteTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
        gl.glBindTexture.argtypes = [ctypes.c_uint, ctypes.c_uint]
        gl.glTexParameteri.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
        gl.glPixelStorei.argtypes = [ctypes.c_uint, ctypes.c_int]
        gl.glTexImage2D.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
        ]
        gl.glEnableClientState.argtypes = [ctypes.c_uint]
        gl.glDisableClientState.argtypes = [ctypes.c_uint]
        gl.glVertexPointer.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_int, ctypes.c_void_p]
        gl.glTexCoordPointer.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_int, ctypes.c_void_p]
        gl.glDrawElements.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]
        gl.glDrawArrays.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_int]
        gl.glReadPixels.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
        ]
        gl.glBegin.argtypes = [ctypes.c_uint]
        gl.glEnd.argtypes = []
        gl.glTexCoord2f.argtypes = [ctypes.c_float, ctypes.c_float]
        gl.glVertex2f.argtypes = [ctypes.c_float, ctypes.c_float]

    def _init_context(self) -> None:
        self._hwnd = self._user32.CreateWindowExW(
            0, "STATIC", "BazaarSpineGL", 0, 0, 0, 16, 16, 0, 0, 0, 0
        )
        if not self._hwnd:
            raise RuntimeError("Failed to create hidden OpenGL window")
        self._hdc = self._user32.GetDC(self._hwnd)
        pfd = _PIXELFORMATDESCRIPTOR()
        pfd.nSize = ctypes.sizeof(_PIXELFORMATDESCRIPTOR)
        pfd.nVersion = 1
        pfd.dwFlags = 0x00000004 | 0x00000020 | 0x00000001  # DRAW_TO_WINDOW | SUPPORT_OPENGL | DOUBLEBUFFER
        pfd.cColorBits = 32
        pfd.cAlphaBits = 8
        pfd.cDepthBits = 24
        pfd.cStencilBits = 8
        pf = self._gdi32.ChoosePixelFormat(self._hdc, ctypes.byref(pfd))
        if not pf or not self._gdi32.SetPixelFormat(self._hdc, pf, ctypes.byref(pfd)):
            self.close()
            raise RuntimeError("Failed to set OpenGL pixel format")
        self._hrc = self._gl.wglCreateContext(self._hdc)
        if not self._hrc or not self._gl.wglMakeCurrent(self._hdc, self._hrc):
            self.close()
            raise RuntimeError("Failed to create OpenGL context")

    def _load_proc(self, names: tuple[str, ...], restype, argtypes):
        for name in names:
            addr = self._gl.wglGetProcAddress(name.encode("ascii"))
            if addr:
                return ctypes.WINFUNCTYPE(restype, *argtypes)(addr)
        raise RuntimeError(f"OpenGL extension function unavailable: {names[0]}")

    def _init_fbo_procs(self) -> None:
        self._glGenFramebuffers = self._load_proc(
            ("glGenFramebuffers", "glGenFramebuffersEXT"),
            None,
            [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)],
        )
        self._glDeleteFramebuffers = self._load_proc(
            ("glDeleteFramebuffers", "glDeleteFramebuffersEXT"),
            None,
            [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)],
        )
        self._glBindFramebuffer = self._load_proc(
            ("glBindFramebuffer", "glBindFramebufferEXT"),
            None,
            [ctypes.c_uint, ctypes.c_uint],
        )
        self._glFramebufferTexture2D = self._load_proc(
            ("glFramebufferTexture2D", "glFramebufferTexture2DEXT"),
            None,
            [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_int],
        )
        self._glGenRenderbuffers = self._load_proc(
            ("glGenRenderbuffers", "glGenRenderbuffersEXT"),
            None,
            [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)],
        )
        self._glDeleteRenderbuffers = self._load_proc(
            ("glDeleteRenderbuffers", "glDeleteRenderbuffersEXT"),
            None,
            [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)],
        )
        self._glBindRenderbuffer = self._load_proc(
            ("glBindRenderbuffer", "glBindRenderbufferEXT"),
            None,
            [ctypes.c_uint, ctypes.c_uint],
        )
        self._glRenderbufferStorage = self._load_proc(
            ("glRenderbufferStorage", "glRenderbufferStorageEXT"),
            None,
            [ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int],
        )
        self._glFramebufferRenderbuffer = self._load_proc(
            ("glFramebufferRenderbuffer", "glFramebufferRenderbufferEXT"),
            None,
            [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
        )
        self._glCheckFramebufferStatus = self._load_proc(
            ("glCheckFramebufferStatus", "glCheckFramebufferStatusEXT"),
            ctypes.c_uint,
            [ctypes.c_uint],
        )
        try:
            self._glBlendFuncSeparate = self._load_proc(
                ("glBlendFuncSeparate", "glBlendFuncSeparateEXT"),
                None,
                [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint],
            )
        except RuntimeError:
            self._glBlendFuncSeparate = None

    def _make_current(self) -> None:
        if not self._closed and self._hdc and self._hrc:
            self._gl.wglMakeCurrent(self._hdc, self._hrc)

    def _upload_pil_image(self, image: Image.Image) -> int:
        gl = self._gl
        tex = ctypes.c_uint(0)
        gl.glGenTextures(1, ctypes.byref(tex))
        gl.glBindTexture(GL_TEXTURE_2D, tex.value)
        gl.glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        raw = image.tobytes("raw", "RGBA")
        gl.glTexImage2D(
            GL_TEXTURE_2D,
            0,
            GL_RGBA8,
            image.width,
            image.height,
            0,
            GL_RGBA,
            GL_UNSIGNED_BYTE,
            raw,
        )
        return tex.value

    def _upload_pages(self, preloaded_pages: list[Image.Image] | None = None) -> None:
        self._make_current()
        if preloaded_pages and len(preloaded_pages) == len(self.runtime.pages):
            for im in preloaded_pages:
                self._page_textures.append(self._upload_pil_image(im))
            return
        for page in self.runtime.pages:
            with Image.open(page.path) as loaded:
                im = loaded.convert("RGBA")
                self._page_textures.append(self._upload_pil_image(im))

    def _ensure_fbo(self, width: int, height: int) -> None:
        if self._fbo and self._fbo_w == width and self._fbo_h == height:
            return
        gl = self._gl
        if self._fbo:
            self._glDeleteFramebuffers(1, ctypes.byref(ctypes.c_uint(self._fbo)))
            gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(self._color_tex)))
            self._glDeleteRenderbuffers(1, ctypes.byref(ctypes.c_uint(self._rbo)))

        fbo = ctypes.c_uint(0)
        self._glGenFramebuffers(1, ctypes.byref(fbo))
        self._glBindFramebuffer(GL_FRAMEBUFFER, fbo.value)

        tex = ctypes.c_uint(0)
        gl.glGenTextures(1, ctypes.byref(tex))
        gl.glBindTexture(GL_TEXTURE_2D, tex.value)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        gl.glTexImage2D(
            GL_TEXTURE_2D, 0, GL_RGBA8, width, height, 0, GL_RGBA, GL_UNSIGNED_BYTE, None
        )
        self._glFramebufferTexture2D(
            GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex.value, 0
        )

        rbo = ctypes.c_uint(0)
        self._glGenRenderbuffers(1, ctypes.byref(rbo))
        self._glBindRenderbuffer(GL_RENDERBUFFER, rbo.value)
        self._glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH24_STENCIL8, width, height)
        self._glFramebufferRenderbuffer(
            GL_FRAMEBUFFER, GL_DEPTH_STENCIL_ATTACHMENT, GL_RENDERBUFFER, rbo.value
        )

        status = self._glCheckFramebufferStatus(GL_FRAMEBUFFER)
        if status != GL_FRAMEBUFFER_COMPLETE:
            raise RuntimeError(f"OpenGL FBO incomplete: 0x{status:x}")

        self._fbo = fbo.value
        self._color_tex = tex.value
        self._rbo = rbo.value
        self._fbo_w = width
        self._fbo_h = height
        self._read_buf = (ctypes.c_ubyte * (width * height * 4))()

    def _set_blend(self, blend: str, pma: bool) -> None:
        gl = self._gl
        if blend == "additive":
            src = GL_ONE if pma else GL_SRC_ALPHA
            if self._glBlendFuncSeparate:
                self._glBlendFuncSeparate(src, GL_ONE, GL_ZERO, GL_ONE)
            else:
                gl.glBlendFunc(src, GL_ONE)
        elif blend == "multiply":
            gl.glBlendFunc(GL_DST_COLOR, GL_ONE_MINUS_SRC_ALPHA)
        elif blend == "screen":
            gl.glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_COLOR)
        else:
            src = GL_ONE if pma else GL_SRC_ALPHA
            if self._glBlendFuncSeparate:
                self._glBlendFuncSeparate(src, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
            else:
                gl.glBlendFunc(src, GL_ONE_MINUS_SRC_ALPHA)

    def set_custom_background(self, image: Image.Image | None) -> None:
        """Upload or clear a secondary background texture (used for live portrait preview)."""
        if self._closed:
            return
        self._make_current()
        if self._custom_bg_texture:
            self._gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(self._custom_bg_texture)))
            self._custom_bg_texture = 0
        if image is not None:
            self._custom_bg_texture = self._upload_pil_image(image.convert("RGBA"))

    def render_viewport(
        self,
        frame: EvaluatedFrame,
        width: int,
        height: int,
        *,
        root_screen_x: float,
        root_screen_y: float,
        pixels_per_spine_unit: float,
        bg_rect: tuple[int, int, int, int] | None = None,
        clear_rgba: tuple[float, float, float, float] = (17 / 255, 21 / 255, 28 / 255, 1.0),
        use_custom_bg: bool = False,
    ) -> Image.Image:
        """Render background + Spine frame directly into a (width, height) RGBA PIL image."""
        self._make_current()
        self._ensure_fbo(width, height)
        gl = self._gl

        self._glBindFramebuffer(GL_FRAMEBUFFER, self._fbo)
        gl.glViewport(0, 0, width, height)
        gl.glClearColor(*clear_rgba)
        gl.glClearStencil(0)
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_STENCIL_BUFFER_BIT)

        # Projection: top-left (0, 0), bottom-right (width, height) matching PIL/Tkinter
        gl.glMatrixMode(GL_PROJECTION)
        gl.glLoadIdentity()
        gl.glOrtho(0.0, float(width), float(height), 0.0, -1.0, 1.0)
        gl.glMatrixMode(GL_MODELVIEW)
        gl.glLoadIdentity()

        gl.glEnable(GL_TEXTURE_2D)
        gl.glEnable(GL_BLEND)
        gl.glDisable(GL_STENCIL_TEST)

        # 1. Draw background quad if available
        active_bg_tex = self._custom_bg_texture if use_custom_bg else self._bg_texture
        if active_bg_tex and bg_rect is not None:
            bx, by, bw, bh = bg_rect
            gl.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
            gl.glBindTexture(GL_TEXTURE_2D, active_bg_tex)
            gl.glColor4f(1.0, 1.0, 1.0, 1.0)
            gl.glBegin(GL_QUADS)
            gl.glTexCoord2f(0.0, 0.0)
            gl.glVertex2f(float(bx), float(by))
            gl.glTexCoord2f(1.0, 0.0)
            gl.glVertex2f(float(bx + bw), float(by))
            gl.glTexCoord2f(1.0, 1.0)
            gl.glVertex2f(float(bx + bw), float(by + bh))
            gl.glTexCoord2f(0.0, 1.0)
            gl.glVertex2f(float(bx), float(by + bh))
            gl.glEnd()

        # 2. Switch to Spine world-space ortho mapped onto (root_screen_x, root_screen_y, ppu):
        # screen_x = root_screen_x + wx * ppu  =>  wx = (screen_x - root_screen_x) / ppu
        # screen_y = root_screen_y - wy * ppu  =>  wy = (root_screen_y - screen_y) / ppu
        ppu = max(pixels_per_spine_unit, 1e-6)
        world_left = -root_screen_x / ppu
        world_right = (width - root_screen_x) / ppu
        world_bottom = (root_screen_y - height) / ppu
        world_top = root_screen_y / ppu

        gl.glMatrixMode(GL_PROJECTION)
        gl.glLoadIdentity()
        gl.glOrtho(world_left, world_right, world_bottom, world_top, -1.0, 1.0)
        gl.glMatrixMode(GL_MODELVIEW)
        gl.glLoadIdentity()

        gl.glEnableClientState(GL_VERTEX_ARRAY)
        gl.glEnableClientState(GL_TEXTURE_COORD_ARRAY)

        bound_page = -1
        pages = self.runtime.pages
        for item in frame.draw_items:
            if item.kind == "clip_start":
                verts = item.vertices or []
                if len(verts) >= 6:
                    gl.glEnable(GL_STENCIL_TEST)
                    gl.glStencilMask(0xFF)
                    gl.glClear(GL_STENCIL_BUFFER_BIT)
                    gl.glColorMask(0, 0, 0, 0)
                    gl.glStencilFunc(GL_ALWAYS, 1, 0xFF)
                    gl.glStencilOp(GL_KEEP, GL_KEEP, GL_REPLACE)
                    gl.glDisable(GL_TEXTURE_2D)
                    gl.glDisableClientState(GL_TEXTURE_COORD_ARRAY)
                    v_arr = array.array("f", verts)
                    v_addr, _ = v_arr.buffer_info()
                    gl.glVertexPointer(2, GL_FLOAT, 0, v_addr)
                    gl.glDrawArrays(GL_TRIANGLE_FAN, 0, len(verts) // 2)
                    gl.glEnableClientState(GL_TEXTURE_COORD_ARRAY)
                    gl.glEnable(GL_TEXTURE_2D)
                    gl.glColorMask(1, 1, 1, 1)
                    gl.glStencilFunc(GL_EQUAL, 1, 0xFF)
                    gl.glStencilMask(0x00)
                continue
            if item.kind == "clip_end":
                gl.glStencilMask(0xFF)
                gl.glDisable(GL_STENCIL_TEST)
                continue

            if not item.vertices or not item.uvs or not item.triangles:
                continue
            p_idx = item.page_index
            if p_idx >= len(self._page_textures):
                continue
            if p_idx != bound_page:
                gl.glBindTexture(GL_TEXTURE_2D, self._page_textures[p_idx])
                bound_page = p_idx
            pma = pages[p_idx].pma
            self._set_blend(item.blend, pma)
            if pma:
                gl.glColor4f(item.r * item.a, item.g * item.a, item.b * item.a, item.a)
            else:
                gl.glColor4f(item.r, item.g, item.b, item.a)

            v_arr = array.array("f", item.vertices)
            u_arr = item.uvs_arr if item.uvs_arr is not None else array.array("f", item.uvs)
            i_arr = (
                item.triangles_arr
                if item.triangles_arr is not None
                else array.array("I", item.triangles)
            )
            v_addr, _ = v_arr.buffer_info()
            u_addr, _ = u_arr.buffer_info()
            i_addr, _ = i_arr.buffer_info()
            gl.glVertexPointer(2, GL_FLOAT, 0, v_addr)
            gl.glTexCoordPointer(2, GL_FLOAT, 0, u_addr)
            gl.glDrawElements(GL_TRIANGLES, len(i_arr), GL_UNSIGNED_INT, i_addr)

        gl.glDisable(GL_STENCIL_TEST)
        gl.glDisableClientState(GL_TEXTURE_COORD_ARRAY)
        gl.glDisableClientState(GL_VERTEX_ARRAY)

        gl.glPixelStorei(GL_PACK_ALIGNMENT, 1)
        gl.glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE, self._read_buf)
        # Flip vertically (OpenGL bottom-up -> PIL top-down) via negative stride
        return Image.frombuffer(
            "RGBA", (width, height), bytes(self._read_buf), "raw", "RGBA", 0, -1
        ).copy()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._hdc and self._hrc:
                self._gl.wglMakeCurrent(self._hdc, self._hrc)
                if self._fbo:
                    self._glDeleteFramebuffers(1, ctypes.byref(ctypes.c_uint(self._fbo)))
                    self._gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(self._color_tex)))
                    self._glDeleteRenderbuffers(1, ctypes.byref(ctypes.c_uint(self._rbo)))
                for tid in self._page_textures:
                    self._gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(tid)))
                if self._bg_texture:
                    self._gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(self._bg_texture)))
                if self._custom_bg_texture:
                    self._gl.glDeleteTextures(1, ctypes.byref(ctypes.c_uint(self._custom_bg_texture)))
                self._gl.wglMakeCurrent(None, None)
                self._gl.wglDeleteContext(self._hrc)
        except Exception:
            pass
        try:
            if self._hwnd and self._hdc:
                self._user32.ReleaseDC(self._hwnd, self._hdc)
            if self._hwnd:
                self._user32.DestroyWindow(self._hwnd)
        except Exception:
            pass
        self._hrc = None
        self._hdc = None
        self._hwnd = None

    def __del__(self) -> None:
        self.close()
