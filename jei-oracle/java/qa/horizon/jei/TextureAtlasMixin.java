package qa.horizon.jei.mixin;

import java.util.List;
import java.util.Map;
import net.minecraft.client.renderer.texture.TextureAtlas;
import net.minecraft.client.renderer.texture.TextureAtlasSprite;
import net.minecraft.resources.ResourceLocation;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import qa.horizon.jei.JeiProbe;

// Hold stitched atlas animations at their first frame while draw-reference frames are captured.
@Mixin(value = TextureAtlas.class, remap = false)
abstract class TextureAtlasMixin {
    @Shadow
    private List<TextureAtlasSprite.Ticker> animatedTextures;

    @Shadow
    private Map<ResourceLocation, TextureAtlasSprite> texturesByName;

    @Unique
    private boolean horizonDrawReferenceFrozen;

    @Inject(method = "cycleAnimationFrames()V", at = @At("HEAD"), cancellable = true, remap = false)
    private void freezeDrawReference(CallbackInfo ci) {
        if (!JeiProbe.inDrawReferencePhase()) {
            horizonDrawReferenceFrozen = false;
            return;
        }
        if (!horizonDrawReferenceFrozen) {
            if (!animatedTextures.isEmpty()) {
                ((TextureAtlas) (Object) this).bind();
                for (TextureAtlasSprite sprite : texturesByName.values()) {
                    if (sprite.contents().getUniqueFrames().count() > 1) {
                        sprite.uploadFirstFrame();
                    }
                }
            }
            horizonDrawReferenceFrozen = true;
        }
        ci.cancel();
    }
}
