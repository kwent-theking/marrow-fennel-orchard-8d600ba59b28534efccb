package qa.horizon.jei;

import com.mojang.blaze3d.systems.RenderSystem;
import com.mojang.blaze3d.vertex.MeshData;
import com.mojang.blaze3d.vertex.VertexFormat;
import com.mojang.blaze3d.vertex.VertexFormatElement;
import java.lang.reflect.Field;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import net.minecraft.ChatFormatting;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.Font;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.renderer.texture.AbstractTexture;
import net.minecraft.client.renderer.texture.TextureAtlas;
import net.minecraft.client.renderer.texture.TextureAtlasSprite;
import net.minecraft.client.renderer.texture.TextureManager;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.chat.Style;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.FormattedCharSequence;
import net.minecraft.world.item.ItemStack;
import org.joml.Matrix4f;
import org.joml.Vector3f;

/**
 * Records one recipe layout's GuiGraphics calls during the catalog export
 * instead of drawing them: catalog draw ops (the Rust {@code jei::Command}s),
 * and beside them a box per op placed by JOML, for the stand check. A call it
 * cannot express marks the recipe uncaptured, and the export keeps the
 * recipe's slot preview.
 */
public final class DrawCapture {
    static final int MAX_OPS = 256;
    private static final int MAX_TEXT = 256;
    /** The limits {@code jei::Draw::is_valid} checks. */
    private static final float EXTENT = 4096f;
    private static final float POSE_EXTENT = 65536f;
    private static final float POSITION_EPSILON = 1e-3f;
    private static final float UV_EPSILON = 1e-6f;
    private static final int ATLAS_GRID = 64;
    private static final List<String> ENGINE_FRAMES = List.of("java.", "jdk.", "sun.", "net.minecraft.",
        "com.mojang.", "net.neoforged.", "org.spongepowered.", "com.llamalad7.", "qa.horizon.");

    record Result(List<Map<String, Object>> ops, List<Map<String, Object>> evidence, String reason, String hint,
                  boolean recoveredGradient) {
        static Result skipped(String reason) {
            return new Result(List.of(), List.of(), reason, "", false);
        }

        boolean captured() {
            return reason == null && ops.stream().anyMatch(op ->
                !"scissor_push".equals(op.get("op")) && !"scissor_pop".equals(op.get("op")));
        }
    }

    private record Source(String texture, float u0, float v0, float du, float dv, int width, int height) {}

    private static final class AtlasGrid {
        private final TextureAtlasSprite[][] cells;

        private AtlasGrid(TextureAtlasSprite[][] cells) {
            this.cells = cells;
        }

        TextureAtlasSprite find(float u, float v) {
            if (Float.isNaN(u) || Float.isNaN(v)) return null;
            var bucket = cells[cell(v) * ATLAS_GRID + cell(u)];
            if (bucket == null) return null;
            for (var sprite : bucket) {
                if (u >= sprite.getU0() && u <= sprite.getU1() && v >= sprite.getV0() && v <= sprite.getV1()) {
                    return sprite;
                }
            }
            return null;
        }
    }

    private static List<Map<String, Object>> ops;
    private static List<Map<String, Object>> evidence;
    private static String reason;
    private static String hint;
    private static float originX;
    private static float originY;
    private static final List<float[]> SCISSORS = new ArrayList<>();
    private static DrawableCapture.Animation animation;
    private static boolean recoveredGradient;
    private static Field byPath;
    private static Field textureId;
    private static Field texturesByName;
    private static final Map<Integer, Map.Entry<ResourceLocation, AbstractTexture>> TEXTURES = new HashMap<>();
    private static final Set<Integer> UNKNOWN_TEXTURES = new HashSet<>();
    private static final Map<TextureAtlas, AtlasGrid> ATLASES = new IdentityHashMap<>();
    private static final Map<ResourceLocation, Optional<String>> SPRITE_FILES = new HashMap<>();
    private static final Map<ResourceLocation, Boolean> TEXTURE_FILES = new HashMap<>();

    private DrawCapture() {}

    public static boolean active() {
        return ops != null;
    }

    static void begin(int x, int y) {
        ops = new ArrayList<>();
        evidence = new ArrayList<>();
        reason = null;
        hint = null;
        originX = x;
        originY = y;
        SCISSORS.clear();
        animation = null;
        recoveredGradient = false;
        UNKNOWN_TEXTURES.clear();
    }

    static Result end() {
        if (!SCISSORS.isEmpty()) uncaptured("scissor_stack");
        SCISSORS.clear();
        var result = new Result(ops, evidence, reason, hint, recoveredGradient);
        ops = null;
        evidence = null;
        return result;
    }

    /** Marks the recipe uncaptured: the first reason, and the innermost frame outside the engine. */
    public static void uncaptured(String why) {
        if (ops == null || reason != null) return;
        reason = why;
        hint = StackWalker.getInstance().walk(frames -> frames
            .map(frame -> frame.getClassName() + "." + frame.getMethodName())
            .filter(name -> ENGINE_FRAMES.stream().noneMatch(name::startsWith))
            .findFirst().orElse(""));
    }

    public static void text(GuiGraphics graphics, Font font, String text, int x, int y, int color, boolean shadow) {
        if (font != Minecraft.getInstance().font) {
            uncaptured("font");
            return;
        }
        text(graphics, text, x, y, color, shadow);
    }

    public static void text(GuiGraphics graphics, Font font, FormattedCharSequence text, int x, int y, int color,
                            boolean shadow) {
        if (font != Minecraft.getInstance().font) {
            uncaptured("font");
            return;
        }
        int[] base = {color};
        var legacy = legacy(text, base);
        if (legacy != null) text(graphics, legacy, x, y, base[0], shadow);
    }

    private static void text(GuiGraphics graphics, String text, int x, int y, int color, boolean shadow) {
        if (text.getBytes(StandardCharsets.UTF_8).length > MAX_TEXT) {
            uncaptured("long_text");
            return;
        }
        var pose = graphics.pose().last().pose();
        addOp(pose, "text", text, x, y, List.of(color, shadow),
            Map.of("kind", "text", "key", text, "rect", origin(pose, x, y), "color", color));
    }

    public static void item(GuiGraphics graphics, ItemStack stack, int x, int y) {
        var id = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
        var pose = graphics.pose().last().pose();
        addOp(pose, "item", id, x, y, List.of(stack.getCount()),
            Map.of("kind", "item", "key", id, "rect", origin(pose, x, y)));
    }

    public static void fill(GuiGraphics graphics, int x1, int y1, int x2, int y2, int color) {
        float x = Math.min(x1, x2);
        float y = Math.min(y1, y2);
        float w = Math.abs(x2 - x1);
        float h = Math.abs(y2 - y1);
        if (!near(w, h)) {
            uncaptured("out_of_range");
            return;
        }
        var pose = graphics.pose().last().pose();
        addOp(pose, "fill", null, x, y, List.of(w, h, color),
            Map.of("kind", "fill", "key", "", "rect", bounds(pose, x, y, w, h), "color", color));
    }

    public static void gradient(GuiGraphics graphics, int x1, int y1, int x2, int y2, int start, int end) {
        recoveredGradient = true;
        float x = Math.min(x1, x2);
        float y = Math.min(y1, y2);
        float w = Math.abs((float) x2 - x1);
        float h = Math.abs((float) y2 - y1);
        if (w == 0 || h == 0) return;
        if (!near(w, h)) {
            uncaptured("out_of_range");
            return;
        }
        var pose = graphics.pose().last().pose();
        if (pose.m03() != 0 || pose.m13() != 0 || pose.m33() != 1) {
            uncaptured("gradient_pose");
            return;
        }
        int top = y1 <= y2 ? start : end;
        int bottom = y1 <= y2 ? end : start;
        addOp(pose, "gradient", null, x, y, List.of(w, h, top, bottom),
            Map.of("kind", "gradient", "key", "", "rect", bounds(pose, x, y, w, h),
                "color", top, "bottom", bottom));
    }

    public static void pushScissor(int x1, int y1, int x2, int y2) {
        if (!room()) return;
        // GuiGraphics receives screen coordinates. The caller already applied any recipe pose.
        float left = x1;
        float top = y1;
        float right = Math.max(left, x2);
        float bottom = Math.max(top, y2);
        if (!near(left, top, right, bottom)) {
            uncaptured("out_of_range");
            return;
        }
        var clip = new float[] {left, top, right, bottom};
        if (!SCISSORS.isEmpty()) {
            var parent = SCISSORS.getLast();
            clip[0] = Math.max(clip[0], parent[0]);
            clip[1] = Math.max(clip[1], parent[1]);
            clip[2] = Math.min(clip[2], parent[2]);
            clip[3] = Math.min(clip[3], parent[3]);
        }
        SCISSORS.add(clip);
        ops.add(Map.of("op", "scissor_push", "args", List.of(left, top, right, bottom)));
        evidence.add(Map.of("kind", "scissor_push", "key", "",
            "rect", List.of(left - originX, top - originY, right - left, bottom - top)));
    }

    public static void popScissor() {
        if (!room()) return;
        if (SCISSORS.isEmpty()) {
            uncaptured("scissor_stack");
            return;
        }
        SCISSORS.removeLast();
        ops.add(Map.of("op", "scissor_pop", "args", List.of()));
        evidence.add(Map.of("kind", "scissor_pop", "key", "", "rect", List.of(0, 0, 0, 0)));
    }

    public static boolean containsPoint(int x, int y) {
        if (SCISSORS.isEmpty()) return true;
        // GuiGraphics.ScissorStack.containsPoint queries the outermost rectangle.
        var clip = SCISSORS.getFirst();
        return x >= clip[0] && x < clip[2] && y >= clip[1] && y < clip[3];
    }

    static void animated(DrawableCapture.Animation data, Runnable drawFull, Runnable drawOriginal) {
        if (animation != null || reason != null || !data.valid()) {
            drawOriginal.run();
            return;
        }
        int start = ops.size();
        var savedScissors = List.copyOf(SCISSORS);
        boolean savedGradient = recoveredGradient;
        animation = data;
        try {
            drawFull.run();
        } finally {
            animation = null;
        }
        if (reason != null || ops.size() != start + 1 || !"animated_blit".equals(ops.get(start).get("op"))) {
            ops.subList(start, ops.size()).clear();
            evidence.subList(start, evidence.size()).clear();
            reason = null;
            hint = null;
            SCISSORS.clear();
            SCISSORS.addAll(savedScissors);
            recoveredGradient = savedGradient;
            drawOriginal.run();
        }
    }

    /** The textured quads of one immediate draw (BufferUploader.drawWithShader), already posed. */
    public static void quads(MeshData mesh) {
        if (reason != null) return;
        var state = mesh.drawState();
        var format = state.format();
        if (state.mode() != VertexFormat.Mode.QUADS || !format.contains(VertexFormatElement.POSITION)
                || !format.contains(VertexFormatElement.UV0)) {
            uncaptured("vertex_format");
            return;
        }
        var texture = boundTexture();
        if (texture == null) return;
        var buffer = mesh.vertexBuffer().duplicate().order(ByteOrder.nativeOrder());
        int stride = format.getVertexSize();
        int position = format.getOffset(VertexFormatElement.POSITION);
        int uv = format.getOffset(VertexFormatElement.UV0);
        int color = format.contains(VertexFormatElement.COLOR) ? format.getOffset(VertexFormatElement.COLOR) : -1;
        float[] tint = RenderSystem.getShaderColor();
        for (int first = 0; first + 4 <= state.vertexCount() && reason == null; first += 4) {
            var corners = new float[4][];
            int argb = -1;
            for (int i = 0; i < 4; i++) {
                int at = (first + i) * stride;
                corners[i] = new float[] {buffer.getFloat(at + position), buffer.getFloat(at + position + 4),
                    buffer.getFloat(at + uv), buffer.getFloat(at + uv + 4)};
                int vertex = color < 0 ? -1 : argbFromVertex(buffer.getInt(at + color));
                if (i > 0 && vertex != argb) {
                    uncaptured("gradient");
                    return;
                }
                argb = vertex;
            }
            quad(texture, corners, tinted(argb, tint));
        }
    }

    static void scene(Matrix4f pose, Map<String, Object> args) {
        if (!room()) return;
        var values = new ArrayList<Float>(16);
        for (float value : pose.get(new float[16])) {
            if (!Float.isFinite(value) || Math.abs(value) > POSE_EXTENT) {
                uncaptured("scene_pose");
                return;
            }
            values.add(value);
        }
        ops.add(Map.of("op", "scene", "pose", values, "args", args));
        evidence.add(Map.of("kind", "scene", "key", args.get("id")));
    }

    private static boolean room() {
        if (reason != null) return false;
        if (ops.size() < MAX_OPS) return true;
        uncaptured("too_many_ops");
        return false;
    }

    private static boolean near(float... values) {
        for (float value : values) {
            if (!Float.isFinite(value) || Math.abs(value) > EXTENT) return false;
        }
        return true;
    }

    private static boolean close(float a, float b, float epsilon) {
        return Math.abs(a - b) <= epsilon;
    }

    private static boolean translationOnly(Matrix4f pose) {
        return pose.m00() == 1f && pose.m11() == 1f && pose.m01() == 0f && pose.m10() == 0f;
    }

    /** One op at (x, y) under {@code pose}: a pose that only translates is folded into x and y. */
    private static void addOp(Matrix4f pose, String op, String head, float x, float y, List<Object> tail,
                               Map<String, Object> box) {
        if (!room()) return;
        var call = new LinkedHashMap<String, Object>();
        if (translationOnly(pose)) {
            x += pose.m30();
            y += pose.m31();
        } else {
            var values = pose.get(new float[16]);
            var list = new ArrayList<Float>(16);
            for (float value : values) {
                if (!Float.isFinite(value) || Math.abs(value) > POSE_EXTENT) {
                    uncaptured("pose");
                    return;
                }
                list.add(value);
            }
            call.put("pose", list);
        }
        if (!near(x, y)) {
            uncaptured("out_of_range");
            return;
        }
        var arguments = new ArrayList<Object>();
        if (head != null) arguments.add(head);
        arguments.add(x);
        arguments.add(y);
        arguments.addAll(tail);
        call.put("op", op);
        call.put("args", arguments);
        ops.add(call);
        evidence.add(box);
    }

    private static List<Float> origin(Matrix4f pose, float x, float y) {
        var at = pose.transformPosition(x, y, 0f, new Vector3f());
        return List.of(at.x - originX, at.y - originY, 0f, 0f);
    }

    private static List<Float> bounds(Matrix4f pose, float x, float y, float w, float h) {
        float minX = Float.POSITIVE_INFINITY;
        float minY = Float.POSITIVE_INFINITY;
        float maxX = Float.NEGATIVE_INFINITY;
        float maxY = Float.NEGATIVE_INFINITY;
        for (float[] corner : new float[][] {{x, y}, {x + w, y}, {x + w, y + h}, {x, y + h}}) {
            var at = pose.transformPosition(corner[0], corner[1], 0f, new Vector3f());
            minX = Math.min(minX, at.x);
            minY = Math.min(minY, at.y);
            maxX = Math.max(maxX, at.x);
            maxY = Math.max(maxY, at.y);
        }
        return List.of(minX - originX, minY - originY, maxX - minX, maxY - minY);
    }

    /** VertexFormatElement.COLOR holds the bytes R, G, B, A. */
    private static int argbFromVertex(int abgr) {
        int r = abgr & 0xFF;
        int g = (abgr >> 8) & 0xFF;
        int b = (abgr >> 16) & 0xFF;
        int a = abgr >>> 24;
        return a << 24 | r << 16 | g << 8 | b;
    }

    private static int tinted(int argb, float[] tint) {
        int a = channel(argb >>> 24, tint[3]);
        int r = channel((argb >> 16) & 0xFF, tint[0]);
        int g = channel((argb >> 8) & 0xFF, tint[1]);
        int b = channel(argb & 0xFF, tint[2]);
        return a << 24 | r << 16 | g << 8 | b;
    }

    private static int channel(int value, float factor) {
        return Math.max(0, Math.min(255, Math.round(value * factor)));
    }

    private static void quad(Map.Entry<ResourceLocation, AbstractTexture> texture, float[][] v, int color) {
        float minX = Float.POSITIVE_INFINITY;
        float minY = Float.POSITIVE_INFINITY;
        float maxX = Float.NEGATIVE_INFINITY;
        float maxY = Float.NEGATIVE_INFINITY;
        for (float[] vertex : v) {
            minX = Math.min(minX, vertex[0]);
            minY = Math.min(minY, vertex[1]);
            maxX = Math.max(maxX, vertex[0]);
            maxY = Math.max(maxY, vertex[1]);
        }
        if (maxX - minX < POSITION_EPSILON || maxY - minY < POSITION_EPSILON) return;
        int topLeft = -1;
        int bottomRight = -1;
        for (int i = 0; i < 4; i++) {
            boolean left = close(v[i][0], minX, POSITION_EPSILON);
            boolean right = close(v[i][0], maxX, POSITION_EPSILON);
            boolean top = close(v[i][1], minY, POSITION_EPSILON);
            boolean bottom = close(v[i][1], maxY, POSITION_EPSILON);
            if (!(left || right) || !(top || bottom)) {
                uncaptured("rotated");
                return;
            }
            if (left && top) topLeft = i;
            if (right && bottom) bottomRight = i;
        }
        if (topLeft < 0 || bottomRight < 0) {
            uncaptured("rotated");
            return;
        }
        for (float[] vertex : v) {
            float u = close(vertex[0], minX, POSITION_EPSILON) ? v[topLeft][2] : v[bottomRight][2];
            float w = close(vertex[1], minY, POSITION_EPSILON) ? v[topLeft][3] : v[bottomRight][3];
            if (!close(vertex[2], u, UV_EPSILON) || !close(vertex[3], w, UV_EPSILON)) {
                uncaptured("rotated_uv");
                return;
            }
        }
        var source = source(texture, (v[topLeft][2] + v[bottomRight][2]) / 2, (v[topLeft][3] + v[bottomRight][3]) / 2);
        if (source == null || !room()) return;
        float u0 = (v[topLeft][2] - source.u0()) / source.du();
        float v0 = (v[topLeft][3] - source.v0()) / source.dv();
        float u1 = (v[bottomRight][2] - source.u0()) / source.du();
        float v1 = (v[bottomRight][3] - source.v0()) / source.dv();
        float w = maxX - minX;
        float h = maxY - minY;
        float u = u0 * source.width();
        float vv = v0 * source.height();
        float uw = (u1 - u0) * source.width();
        float vh = (v1 - v0) * source.height();
        if (!near(minX, minY, w, h, u, vv, uw, vh)) {
            uncaptured("out_of_range");
            return;
        }
        var call = new LinkedHashMap<String, Object>();
        var args = new ArrayList<Object>(List.of(source.texture(), minX, minY, w, h, u, vv, uw, vh,
            (float) source.width(), (float) source.height(), color));
        boolean animated = animation != null;
        if (animated) {
            boolean horizontal = switch (animation.direction()) {
                case LEFT, RIGHT -> true;
                case TOP, BOTTOM -> false;
            };
            if (u < -0.01f || vv < -0.01f || uw <= 0 || vh <= 0
                    || u + uw > source.width() + 0.01f || vv + vh > source.height() + 0.01f
                    || Math.abs((horizontal ? uw : vh) - animation.extent()) > 0.01f) {
                uncaptured("animated_uv");
                return;
            }
            args.add(animation.arguments());
        }
        call.put("op", animated ? "animated_blit" : "blit_scaled");
        call.put("args", args);
        ops.add(call);
        evidence.add(Map.of("kind", animated ? "animated" : "region", "key", source.texture(),
            "rect", List.of(minX - originX, minY - originY, w, h), "uv", List.of(u0, v0, u1, v1), "color", color));
    }

    /** The file a quad samples: an atlas sprite's own PNG, or a standalone texture. */
    private static Source source(Map.Entry<ResourceLocation, AbstractTexture> texture, float u, float v) {
        if (texture.getValue() instanceof TextureAtlas atlas) {
            var sprites = atlasGrid(atlas);
            if (sprites == null) return null;
            var sprite = sprites.find(u, v);
            if (sprite != null) {
                var file = spriteFile(sprite.contents().name());
                if (file.isEmpty()) {
                    uncaptured("sprite_file");
                    return null;
                }
                return new Source(file.get(), sprite.getU0(), sprite.getV0(), sprite.getU1() - sprite.getU0(),
                    sprite.getV1() - sprite.getV0(), sprite.contents().width(), sprite.contents().height());
            }
            uncaptured("sprite");
            return null;
        }
        var location = texture.getKey();
        if (!TEXTURE_FILES.computeIfAbsent(location, DrawCapture::isTextureFile)) {
            uncaptured("texture_file");
            return null;
        }
        return new Source(location.toString(), 0f, 0f, 1f, 1f, 1, 1);
    }

    private static boolean isTextureFile(ResourceLocation location) {
        var path = location.getPath();
        return path.startsWith("textures/") && path.endsWith(".png")
            && Minecraft.getInstance().getResourceManager().getResource(location).isPresent();
    }

    /** A sprite's PNG: GUI sprites live under textures/gui/sprites, block and item sprites under textures. */
    private static Optional<String> spriteFile(ResourceLocation name) {
        return SPRITE_FILES.computeIfAbsent(name, sprite -> {
            var manager = Minecraft.getInstance().getResourceManager();
            for (var prefix : List.of("textures/gui/sprites/", "textures/")) {
                var file = ResourceLocation.fromNamespaceAndPath(sprite.getNamespace(), prefix + sprite.getPath() + ".png");
                if (manager.getResource(file).isPresent()) return Optional.of(file.toString());
            }
            return Optional.empty();
        });
    }

    private static int cell(float coord) {
        if (coord <= 0f) return 0;
        if (coord >= 1f) return ATLAS_GRID - 1;
        int index = (int) (coord * ATLAS_GRID);
        return index >= ATLAS_GRID ? ATLAS_GRID - 1 : index;
    }

    private static AtlasGrid atlasGrid(TextureAtlas atlas) {
        var known = ATLASES.get(atlas);
        if (known != null) return known;
        try {
            if (texturesByName == null) {
                texturesByName = TextureAtlas.class.getDeclaredField("texturesByName");
                texturesByName.setAccessible(true);
            }
            int size = ATLAS_GRID * ATLAS_GRID;
            var buckets = new ArrayList<List<TextureAtlasSprite>>(size);
            for (int i = 0; i < size; i++) buckets.add(null);
            for (var value : ((Map<?, ?>) texturesByName.get(atlas)).values()) {
                if (value instanceof TextureAtlasSprite sprite) {
                    float u0 = sprite.getU0();
                    float u1 = sprite.getU1();
                    float v0 = sprite.getV0();
                    float v1 = sprite.getV1();
                    if (!(u0 <= u1 && v0 <= v1)) continue;
                    int x0 = cell(u0);
                    int x1 = cell(u1);
                    int y0 = cell(v0);
                    int y1 = cell(v1);
                    for (int y = y0; y <= y1; y++) {
                        int row = y * ATLAS_GRID;
                        for (int x = x0; x <= x1; x++) {
                            int idx = row + x;
                            var bucket = buckets.get(idx);
                            if (bucket == null) {
                                bucket = new ArrayList<>();
                                buckets.set(idx, bucket);
                            }
                            bucket.add(sprite);
                        }
                    }
                }
            }
            var cells = new TextureAtlasSprite[size][];
            for (int i = 0; i < size; i++) {
                var bucket = buckets.get(i);
                if (bucket != null) cells[i] = bucket.toArray(TextureAtlasSprite[]::new);
            }
            var grid = new AtlasGrid(cells);
            ATLASES.put(atlas, grid);
            return grid;
        } catch (ReflectiveOperationException | RuntimeException e) {
            uncaptured("reflection");
            return null;
        }
    }

    /** The texture bound to sampler 0, by its GL id among the TextureManager's registered ones. */
    private static Map.Entry<ResourceLocation, AbstractTexture> boundTexture() {
        int id = RenderSystem.getShaderTexture(0);
        var found = TEXTURES.get(id);
        if (found == null && UNKNOWN_TEXTURES.add(id)) {
            indexTextures();
            found = TEXTURES.get(id);
        }
        if (found == null) uncaptured("texture");
        return found;
    }

    private static void indexTextures() {
        try {
            if (byPath == null) {
                byPath = TextureManager.class.getDeclaredField("byPath");
                byPath.setAccessible(true);
                textureId = AbstractTexture.class.getDeclaredField("id");
                textureId.setAccessible(true);
            }
            for (var entry : ((Map<?, ?>) byPath.get(Minecraft.getInstance().getTextureManager())).entrySet()) {
                if (entry.getKey() instanceof ResourceLocation location && entry.getValue() instanceof AbstractTexture texture) {
                    int id = textureId.getInt(texture);
                    if (id != -1) TEXTURES.put(id, Map.entry(location, texture));
                }
            }
        } catch (ReflectiveOperationException | RuntimeException e) {
            uncaptured("reflection");
        }
    }

    private static final class Legacy {
        private final StringBuilder text = new StringBuilder();
        private Style last;
        private Integer rgb;
        private boolean plain;
        private String problem;
    }

    /**
     * A styled sequence as text with legacy section codes, which the Rust HUD
     * reads; one colour that no ChatFormatting names replaces the base colour
     * when every character has it.
     */
    private static String legacy(FormattedCharSequence sequence, int[] color) {
        var out = new Legacy();
        sequence.accept((index, style, codepoint) -> {
            if (!Style.DEFAULT_FONT.equals(style.getFont())) {
                out.problem = "font";
                return false;
            }
            var textColor = style.getColor();
            var named = textColor == null ? null : named(textColor.getValue());
            if (textColor != null && named == null) {
                if (out.rgb != null && out.rgb != textColor.getValue()) {
                    out.problem = "rgb_text";
                    return false;
                }
                out.rgb = textColor.getValue();
            } else {
                out.plain = true;
            }
            if (!style.equals(out.last)) {
                if (out.last != null) out.text.append("§r");
                if (named != null) out.text.append('§').append(named.getChar());
                if (style.isObfuscated()) out.text.append("§k");
                if (style.isBold()) out.text.append("§l");
                if (style.isStrikethrough()) out.text.append("§m");
                if (style.isUnderlined()) out.text.append("§n");
                if (style.isItalic()) out.text.append("§o");
                out.last = style;
            }
            out.text.appendCodePoint(codepoint);
            return true;
        });
        if (out.problem == null && out.rgb != null && out.plain) out.problem = "rgb_text";
        if (out.problem != null) {
            uncaptured(out.problem);
            return null;
        }
        if (out.rgb != null) color[0] = (color[0] & 0xFF000000) | out.rgb;
        return out.text.toString();
    }

    private static ChatFormatting named(int rgb) {
        for (var format : ChatFormatting.values()) {
            if (format.isColor() && format.getColor() != null && format.getColor() == rgb) return format;
        }
        return null;
    }
}
