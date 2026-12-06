package qa.horizon.jei.mixin;

import mezz.jei.api.gui.drawable.IDrawableAnimated;
import mezz.jei.api.gui.drawable.IDrawableAnimated.StartDirection;
import mezz.jei.api.gui.drawable.IDrawableBuilder;
import mezz.jei.api.gui.drawable.IDrawableStatic;
import net.minecraft.resources.ResourceLocation;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;
import qa.horizon.jei.DrawableCapture;

// Only public IGuiHelper factory signatures are used at this boundary.
@Pseudo
@Mixin(targets = {"mezz.jei.library.gui.GuiHelper", "mezz.jei.library.gui.helpers.GuiHelper"}, remap = false)
abstract class GuiHelperMixin {
    @Inject(method = "createAnimatedDrawable(Lmezz/jei/api/gui/drawable/IDrawableStatic;ILmezz/jei/api/gui/drawable/IDrawableAnimated$StartDirection;Z)Lmezz/jei/api/gui/drawable/IDrawableAnimated;",
        at = @At("RETURN"), cancellable = true, require = 0, remap = false)
    private void animated(IDrawableStatic sprite, int ticks, StartDirection direction, boolean inverted,
                          CallbackInfoReturnable<IDrawableAnimated> ci) {
        ci.setReturnValue(DrawableCapture.animated(ci.getReturnValue(), sprite, ticks, direction, inverted));
    }

    @Inject(method = "drawableBuilder(Lnet/minecraft/resources/ResourceLocation;IIII)Lmezz/jei/api/gui/drawable/IDrawableBuilder;",
        at = @At("RETURN"), cancellable = true, require = 0, remap = false)
    private void builder(ResourceLocation texture, int u, int v, int width, int height,
                         CallbackInfoReturnable<IDrawableBuilder> ci) {
        ci.setReturnValue(DrawableCapture.builder(ci.getReturnValue()));
    }

    @Inject(method = "createTickTimer", at = @At("RETURN"), require = 0, remap = false)
    private void timer(int ticks, int max, boolean countDown, CallbackInfoReturnable<Object> ci) {
        DrawableCapture.timer(ci.getReturnValue(), ticks, max, countDown);
    }

    @Inject(method = {
        "createAnimatedDrawable(Lmezz/jei/api/gui/drawable/IDrawableStatic;Lmezz/jei/api/gui/ITickTimer;Lmezz/jei/api/gui/drawable/IDrawableAnimated$StartDirection;)Lmezz/jei/api/gui/drawable/IDrawableAnimated;",
        "createAnimatedDrawable(Lmezz/jei/api/gui/drawable/IDrawableStatic;Lmezz/jei/api/gui/drawable/ITickTimer;Lmezz/jei/api/gui/drawable/IDrawableAnimated$StartDirection;)Lmezz/jei/api/gui/drawable/IDrawableAnimated;"
    }, at = @At("RETURN"), cancellable = true, require = 0, remap = false)
    private void timed(IDrawableStatic sprite, @Coerce Object timer, StartDirection direction,
                       CallbackInfoReturnable<IDrawableAnimated> ci) {
        ci.setReturnValue(DrawableCapture.timed(ci.getReturnValue(), sprite, timer, direction));
    }
}
