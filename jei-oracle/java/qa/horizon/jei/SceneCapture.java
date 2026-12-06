package qa.horizon.jei;

import java.lang.reflect.Method;
import java.util.IdentityHashMap;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.level.block.BaseFireBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.Property;
import org.joml.Matrix4f;

/** Create 6.0.10's GuiGameElement calls from the supported JEI categories. */
public final class SceneCapture {
    private static final Set<String> CATEGORIES = Set.of(
        "create:mixing", "create:automatic_shapeless", "create:automatic_brewing",
        "create:pressing", "create:packing", "create:automatic_packing",
        "create:fan_smoking", "create:fan_haunting", "create:milling", "create:crushing",
        "create:deploying", "create:mechanical_crafting", "create:automatic_shaped",
        "create:sawing", "create:block_cutting");
    private static final Map<Object, Model> BUILDERS = new IdentityHashMap<>();
    private static final StackWalker WALKER = StackWalker.getInstance();
    private static Method partialLocation;
    private static boolean capture;
    private static boolean reference;
    private static Float referenceTick;
    private static boolean hideReference;
    private static int wheels;

    private record Model(String id, BlockState state) {}

    private SceneCapture() {}

    static void begin(String category) {
        capture = CATEGORIES.contains(category);
        wheels = 0;
    }

    static void end() {
        capture = false;
        BUILDERS.clear();
    }

    static void referenceFrame(float tick, boolean hidden) {
        referenceTick = tick;
        hideReference = hidden;
    }

    static void referenceDrawing(boolean active) {
        reference = active;
    }

    public static Float fixedTick() {
        if (capture) return 0f;
        return reference ? referenceTick : null;
    }

    public static void block(Object builder, BlockState state) {
        if (capture) BUILDERS.put(builder, new Model(BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString(), state));
    }

    public static void partial(Object builder, Object partial) {
        if (!capture) return;
        try {
            // Flywheel is a nested Create JAR on the runtime classpath.
            if (partialLocation == null) partialLocation = partial.getClass().getMethod("modelLocation");
            BUILDERS.put(builder, new Model(partialLocation.invoke(partial).toString(), null));
        } catch (ReflectiveOperationException e) {
            DrawCapture.uncaptured("scene_partial");
        }
    }

    /** True when the caller should omit the real model draw. */
    public static boolean intercept(Object builder, Matrix4f pose) {
        if (!capture) return reference && hideReference;
        var model = BUILDERS.remove(builder);
        if (model == null) {
            DrawCapture.uncaptured("scene_model");
            return true;
        }
        String source = WALKER.walk(frames -> frames.map(StackWalker.StackFrame::getClassName)
            .filter(name -> name.startsWith("com.simibubi.create.compat.jei.category."))
            .findFirst().orElse(""));
        String renderer = source.substring(source.lastIndexOf('.') + 1);
        if (renderer.equals("AnimatedBlazeBurner")) {
            DrawCapture.uncaptured("scene_heated_basin");
            return true;
        }
        String id = model.id();
        String motion = switch (id) {
            case "create:block/cogwheel_shaftless" -> switch (renderer) {
                case "AnimatedMixer" -> "mixer_cog";
                case "AnimatedCrafter" -> "crafter_cog";
                default -> "still";
            };
            case "create:block/mechanical_mixer/pole" -> "mixer_pole";
            case "create:block/mechanical_mixer/head" -> "mixer_head";
            case "create:block/mechanical_press/head" -> "press_head";
            case "create:block/encased_fan/propeller" -> "fan_rotor";
            case "create:block/millstone/inner" -> "millstone_cog";
            case "create:block/deployer/pole", "create:block/deployer/hand_holding" -> "deployer_hand";
            case "create:shaft" -> renderer.equals("AnimatedSaw") ? "saw_shaft" : "shaft_z";
            case "create:crushing_wheel" -> wheels++ == 0 ? "crushing_left" : "crushing_right";
            default -> "still";
        };
        var args = new TreeMap<String, Object>();
        args.put("version", 1);
        args.put("id", model.id());
        args.put("motion", motion);
        var state = model.state();
        args.put("light", state != null && state.getBlock() instanceof BaseFireBlock ? "flat" : "create");
        if (state != null) {
            var properties = new TreeMap<String, String>();
            for (var property : state.getProperties()) properties.put(property.getName(), value(state, property));
            args.put("properties", properties);
        }
        DrawCapture.scene(pose, args);
        return true;
    }

    private static <T extends Comparable<T>> String value(BlockState state, Property<T> property) {
        return property.getName(state.getValue(property));
    }
}
