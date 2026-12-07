package qa.horizon.jei;

import java.lang.reflect.Method;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.world.level.block.BaseFireBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.Property;
import net.minecraft.world.level.material.Fluid;
import net.neoforged.neoforge.client.extensions.common.IClientFluidTypeExtensions;
import net.neoforged.neoforge.fluids.FluidStack;
import org.joml.Matrix4f;

/** Create 6.0.10's GuiGameElement, fluid box and flame calls from the supported JEI categories. */
public final class SceneCapture {
    private static final Set<String> CATEGORIES = Set.of(
        "create:mixing", "create:automatic_shapeless", "create:automatic_brewing",
        "create:pressing", "create:packing", "create:automatic_packing",
        "create:fan_smoking", "create:fan_haunting", "create:milling", "create:crushing",
        "create:deploying", "create:mechanical_crafting", "create:automatic_shaped",
        "create:sawing", "create:block_cutting",
        "create:fan_washing", "create:fan_blasting", "create:spout_filling", "create:draining",
        "create:item_application");
    private static final String APPLICATION = "create:item_application";
    private static final String BURNER = "AnimatedBlazeBurner";
    private static final String SPOUT = "AnimatedSpout";
    private static final String FLAME_PARTIAL = "create:block/blaze_burner/flame";
    private static final String FLAME_SPRITE = "create:block/blaze_burner_flame";
    private static final int KINDLED = 3;
    private static final int SEETHING = 4;
    private static final Map<Object, Model> BUILDERS = new IdentityHashMap<>();
    private static final StackWalker WALKER = StackWalker.getInstance();
    private static Method partialLocation;
    private static boolean capture;
    private static boolean reference;
    private static Float referenceTick;
    private static boolean hideReference;
    private static int wheels;
    private static int fluidBoxes;
    private static int burnerHeat;

    private record Model(String id, BlockState state, Fluid fluid) {}

    private SceneCapture() {}

    /**
     * Starts a recipe's capture. The item-application category draws the block of the slot's currently
     * displayed ingredient, which JEI cycles, so a slot with several candidates cannot be a fixed scene.
     */
    static void begin(String category, boolean cyclingApplicationBlock) {
        capture = CATEGORIES.contains(category);
        wheels = 0;
        fluidBoxes = 0;
        burnerHeat = KINDLED;
        if (capture && category.equals(APPLICATION) && cyclingApplicationBlock) {
            capture = false;
            DrawCapture.uncaptured("scene_application_variants");
        }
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

    /** AnimationTickHolder.getRenderTime, with or without a level, while a scene is exported or compared. */
    public static Float fixedTick() {
        if (capture) return 0f;
        return reference ? referenceTick : null;
    }

    public static void block(Object builder, BlockState state) {
        if (capture) BUILDERS.put(builder, new Model(BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString(), state, null));
    }

    /** GuiGameElement.of(Fluid): the builder holds the fluid's legacy block, which renders a full fluid box. */
    public static void fluid(Object builder, Fluid fluid) {
        if (capture) BUILDERS.put(builder, new Model(BuiltInRegistries.FLUID.getKey(fluid).toString(), null, fluid));
    }

    public static void partial(Object builder, Object partial) {
        if (!capture) return;
        try {
            // Flywheel is a nested Create JAR on the runtime classpath.
            if (partialLocation == null) partialLocation = partial.getClass().getMethod("modelLocation");
            BUILDERS.put(builder, new Model(partialLocation.invoke(partial).toString(), null, null));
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
        var args = new TreeMap<String, Object>();
        args.put("version", 1);
        args.put("id", model.id());
        if (model.fluid() != null) {
            args.put("light", "unlit");
            args.put("motion", "still");
            fluidArgs(args, new FluidStack(model.fluid(), 1000), new float[] {0, 0, 0, 1, 1, 1});
            DrawCapture.scene(pose, args);
            return true;
        }
        String renderer = renderer();
        String id = model.id();
        if (renderer.equals(BURNER) && id.endsWith("blaze/super")) burnerHeat = SEETHING;
        args.put("motion", motion(id, renderer));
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

    /**
     * FluidRenderHelper.renderFluidBox from AnimatedSpout and AnimatedItemDrain.
     * True when the caller should omit the real draw.
     */
    public static boolean fluidBox(Object stack, float[] box, Matrix4f pose) {
        if (!capture) return reference && hideReference;
        if (!(stack instanceof FluidStack fluid) || fluid.isEmpty()) {
            DrawCapture.uncaptured("scene_fluid_stack");
            return true;
        }
        var args = new TreeMap<String, Object>();
        args.put("version", 1);
        args.put("id", BuiltInRegistries.FLUID.getKey(fluid.getFluid()).toString());
        args.put("light", "unlit");
        // AnimatedSpout draws the static fluid first and its falling column second.
        args.put("motion", renderer().equals(SPOUT) && fluidBoxes++ == 1 ? "spout_stream" : "still");
        fluidArgs(args, fluid, box);
        DrawCapture.scene(pose, args);
        return true;
    }

    public static boolean replacesFlameDraw() {
        return capture || (reference && hideReference);
    }

    /**
     * The SuperByteBuffer pass of AnimatedBlazeBurner: BLAZE_BURNER_FLAME with the SpriteShiftEntry
     * scrolling UVs. True when the caller should omit the real draw.
     */
    public static boolean flame(Matrix4f pose) {
        if (!capture) return replacesFlameDraw();
        var args = new TreeMap<String, Object>();
        args.put("version", 1);
        args.put("id", FLAME_PARTIAL);
        args.put("light", "unlit");
        args.put("motion", "burner_flame");
        args.put("heat", burnerHeat);
        // AllSpriteShifts.BURNER_FLAME and SUPER_BURNER_FLAME (SEETHING).
        var shift = new TreeMap<String, Object>();
        shift.put("original", FLAME_SPRITE);
        shift.put("target", FLAME_SPRITE + (burnerHeat == SEETHING ? "_superheated_scroll" : "_scroll"));
        args.put("shift", shift);
        DrawCapture.scene(pose, args);
        return true;
    }

    private static void fluidArgs(Map<String, Object> args, FluidStack stack, float[] box) {
        var fluid = stack.getFluid();
        if (fluid.getFluidType().isLighterThanAir()) {
            // renderFluidBox flips gases (invertGasses is true).
            DrawCapture.uncaptured("scene_fluid_gas");
            return;
        }
        var extension = IClientFluidTypeExtensions.of(fluid);
        var texture = extension.getStillTexture(stack);
        if (texture == null) {
            DrawCapture.uncaptured("scene_fluid_texture");
            return;
        }
        var corners = new java.util.ArrayList<Float>(6);
        for (float value : box) corners.add(value);
        var visual = new TreeMap<String, Object>();
        visual.put("box", List.copyOf(corners));
        visual.put("texture", texture.toString());
        visual.put("tint", Integer.toUnsignedLong(extension.getTintColor(stack)));
        args.put("fluid", visual);
    }

    private static String renderer() {
        String source = WALKER.walk(frames -> frames.map(StackWalker.StackFrame::getClassName)
            .filter(name -> name.startsWith("com.simibubi.create.compat.jei.category."))
            .findFirst().orElse(""));
        return source.substring(source.lastIndexOf('.') + 1);
    }

    private static String motion(String id, String renderer) {
        if (renderer.equals(BURNER) && id.endsWith("rods_large")) return "burner_rods";
        if (renderer.equals(SPOUT) && id.equals("create:block/spout/middle")) return "spout_nozzle_middle";
        if (renderer.equals(SPOUT) && id.equals("create:block/spout/bottom")) return "spout_nozzle_bottom";
        return switch (id) {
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
    }

    private static <T extends Comparable<T>> String value(BlockState state, Property<T> property) {
        return property.getName(state.getValue(property));
    }
}
