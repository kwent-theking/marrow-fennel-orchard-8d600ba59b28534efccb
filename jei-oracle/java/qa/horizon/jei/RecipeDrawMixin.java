package qa.horizon.jei.mixin;

import com.llamalad7.mixinextras.injector.wrapmethod.WrapMethod;
import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import mezz.jei.api.gui.IRecipeLayoutDrawable;
import mezz.jei.api.gui.inputs.IJeiInputHandler;
import net.minecraft.client.gui.GuiGraphics;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import qa.horizon.jei.JeiProbe;

@Mixin(targets = "mezz.jei.library.gui.recipes.RecipeLayout", remap = false)
abstract class RecipeDrawMixin {
    @WrapMethod(method = "drawRecipe", remap = false)
    private void recordRecipe(GuiGraphics graphics, int mouseX, int mouseY, Operation<Void> original) {
        IRecipeLayoutDrawable<?> layout = (IRecipeLayoutDrawable<?>) (Object) this;
        JeiProbe.beginDraw(layout);
        original.call(graphics, mouseX, mouseY);
        JeiProbe.endDraw(layout);
    }

    @Inject(method = "addInputHandler", at = @At("HEAD"))
    private void handler(IJeiInputHandler handler, CallbackInfo ci) {
        JeiProbe.inputArea((IRecipeLayoutDrawable<?>) (Object) this, handler);
    }
}
