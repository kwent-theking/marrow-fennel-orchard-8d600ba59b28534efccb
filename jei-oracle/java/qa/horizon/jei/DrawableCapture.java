package qa.horizon.jei;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.Locale;
import java.util.Map;
import java.util.WeakHashMap;
import mezz.jei.api.gui.drawable.IDrawableAnimated;
import mezz.jei.api.gui.drawable.IDrawableAnimated.StartDirection;
import mezz.jei.api.gui.drawable.IDrawableBuilder;
import mezz.jei.api.gui.drawable.IDrawableStatic;
import net.minecraft.client.gui.GuiGraphics;

/** Keeps the arguments of JEI's public drawable factories beside their animated draw call. */
public final class DrawableCapture {
    private record Timer(int ticks, int max, boolean countDown) {}
    private static final Map<Object, Timer> TIMERS = new WeakHashMap<>();
    private static final ThreadLocal<Long> REFERENCE_TICK = new ThreadLocal<>();

    record Animation(int ticks, StartDirection direction, boolean inverted, int max, int extent) {
        boolean valid() {
            return ticks > 0 && ticks <= 1_728_000 && max > 0 && max <= 4096 && extent > 0 && extent <= 4096;
        }

        Map<String, Object> arguments() {
            return Map.of("ticks", ticks, "direction", direction.name().toLowerCase(Locale.ROOT),
                "inverted", inverted, "max", max, "extent", extent);
        }
    }

    private DrawableCapture() {}

    public static void timer(Object timer, int ticks, int max, boolean countDown) {
        if (timer != null) TIMERS.put(timer, new Timer(ticks, max, countDown));
    }

    public static IDrawableAnimated timed(IDrawableAnimated drawable, IDrawableStatic sprite,
                                          Object timer, StartDirection direction) {
        var spec = TIMERS.get(timer);
        if (spec == null) return drawable;
        int dimension = switch (direction) {
            case LEFT, RIGHT -> sprite.getWidth();
            case TOP, BOTTOM -> sprite.getHeight();
        };
        // JEI's 3-arg DrawableAnimated keeps direction as given, whereas Horizon's inverted flag
        // follows JEI's 4-arg constructor (which inverts direction when inverted is true).
        boolean inverted = !spec.countDown();
        StartDirection effective = inverted ? invert(direction) : direction;
        return wrap(drawable, sprite, new Animation(spec.ticks(), effective, inverted, spec.max(), dimension));
    }

    private static StartDirection invert(StartDirection direction) {
        return switch (direction) {
            case TOP -> StartDirection.BOTTOM;
            case BOTTOM -> StartDirection.TOP;
            case LEFT -> StartDirection.RIGHT;
            case RIGHT -> StartDirection.LEFT;
        };
    }

    public static IDrawableAnimated animated(IDrawableAnimated drawable, IDrawableStatic sprite,
                                              int ticks, StartDirection direction, boolean inverted) {
        int max = switch (direction) {
            case LEFT, RIGHT -> sprite.getWidth();
            case TOP, BOTTOM -> sprite.getHeight();
        };
        return wrap(drawable, sprite, new Animation(ticks, direction, inverted, max, max));
    }

    private static IDrawableAnimated wrap(IDrawableAnimated drawable, IDrawableStatic sprite, Animation animation) {
        if (!animation.valid()) return drawable;
        return new IDrawableAnimated() {
            @Override
            public int getWidth() { return drawable.getWidth(); }

            @Override
            public int getHeight() { return drawable.getHeight(); }

            @Override
            public void draw(GuiGraphics graphics, int x, int y) {
                if (DrawCapture.active()) {
                    DrawCapture.animated(animation, () -> sprite.draw(graphics, x, y),
                        () -> drawable.draw(graphics, x, y));
                } else if (!JeiProbe.drawReferenceMode("hidden")) {
                    Long tick = JeiProbe.drawReferenceTick();
                    if (tick == null) {
                        drawable.draw(graphics, x, y);
                        return;
                    }
                    Long previous = REFERENCE_TICK.get();
                    REFERENCE_TICK.set(tick);
                    try {
                        drawable.draw(graphics, x, y);
                    } finally {
                        if (previous == null) REFERENCE_TICK.remove();
                        else REFERENCE_TICK.set(previous);
                    }
                }
            }
        };
    }

    public static IDrawableBuilder builder(IDrawableBuilder builder) {
        return (IDrawableBuilder) Proxy.newProxyInstance(IDrawableBuilder.class.getClassLoader(),
            new Class<?>[] {IDrawableBuilder.class}, (proxy, method, args) -> {
                Object value = invoke(method, builder, args);
                if (value == builder) return proxy;
                if (value instanceof IDrawableBuilder next) return builder(next);
                if (method.getName().equals("buildAnimated") && value instanceof IDrawableAnimated drawable) {
                    if (args.length == 3 && args[0] instanceof Integer ticks
                            && args[1] instanceof StartDirection direction && args[2] instanceof Boolean inverted) {
                        return animated(drawable, builder.build(), ticks, direction, inverted);
                    }
                    if (args.length == 2 && args[1] instanceof StartDirection direction && TIMERS.containsKey(args[0])) {
                        return timed(drawable, builder.build(), args[0], direction);
                    }
                }
                return value;
            });
    }

    private static Object invoke(Method method, Object target, Object[] args) throws Throwable {
        try {
            return method.invoke(target, args);
        } catch (InvocationTargetException error) {
            throw error.getCause();
        }
    }

    public static Long referenceTick() {
        return REFERENCE_TICK.get();
    }
}
